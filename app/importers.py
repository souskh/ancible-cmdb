import json
from pathlib import Path

from bs4 import BeautifulSoup

from app.schemas import InstalledPackageCreate, MachineCreate


def infer_machine_type(virtualization_role: str = "", virtualization_type: str = "", product_name: str = "") -> str:
    product = product_name.strip().lower()
    if not product:
        return "Unknown"
    if "vmware" in product:
        return "Virtual"
    return "Physical"


def format_uptime(seconds: int) -> str:
    days, rem = divmod(max(seconds, 0), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def parse_packages(facts: dict) -> tuple[list[InstalledPackageCreate], bool]:
    if "packages" not in facts:
        return [], False

    raw_packages = facts.get("packages") or {}
    package_manager = facts.get("ansible_pkg_mgr", "") or ""
    packages: list[InstalledPackageCreate] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    for package_name, entries in raw_packages.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            version = str(entry.get("version", "") or "")
            release = str(entry.get("release", "") or "")
            arch = str(entry.get("arch", "") or "")
            source = str(entry.get("source", "") or "")
            manager = str(entry.get("pkg_mgr", "") or package_manager)
            fingerprint = (package_name, version, release, arch, manager)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            packages.append(
                InstalledPackageCreate(
                    name=package_name,
                    version=version,
                    release=release,
                    arch=arch,
                    source=source,
                    package_manager=manager,
                )
            )

    packages.sort(key=lambda package: (package.name.lower(), package.version, package.release, package.arch))
    return packages, True


def detect_json_source_kind(data: dict) -> str:
    if not isinstance(data, dict) or not data:
        return "unknown"

    host_like_entries = [value for value in data.values() if isinstance(value, dict)]
    if not host_like_entries:
        return "unknown"

    package_only_hosts = 0
    inventory_hosts = 0
    inspected = 0
    for entry in host_like_entries[:20]:
        inspected += 1
        facts = entry.get("ansible_facts", {}) if isinstance(entry.get("ansible_facts", {}), dict) else {}
        fact_keys = set(facts.keys())
        package_keys = {"packages", "discovered_interpreter_python"}
        if "packages" in fact_keys and fact_keys.issubset(package_keys):
            package_only_hosts += 1
        elif facts or "hostvars" in entry:
            inventory_hosts += 1

    if inspected and package_only_hosts == inspected:
        return "packages"
    if inventory_hosts or package_only_hosts:
        return "inventory"
    return "unknown"


def text_of(node) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def lines_of(node) -> list[str]:
    if node is None:
        return []
    return [" ".join(line.split()) for line in node.get_text("\n", strip=True).splitlines() if line.strip()]


def table_to_mapping(table) -> dict:
    data = {}
    if table is None:
        return data

    for row in table.find_all("tr", recursive=False):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) < 2:
            continue
        key = text_of(cells[0])
        value_cell = cells[1]
        nested_table = value_cell.find("table", recursive=False)
        if nested_table and "net_overview" not in (nested_table.get("class") or []):
            nested_mapping = table_to_mapping(nested_table)
            data[key] = nested_mapping if nested_mapping else text_of(value_cell)
        else:
            data[key] = text_of(value_cell)

    return data


def parse_networks(section) -> list[dict]:
    rows = []
    if section is None:
        return rows

    nested_tables = section.select("table.net_overview table.net_overview")
    if not nested_tables:
        return rows

    for row in nested_tables[0].find_all("tr")[1:]:
        cells = row.find_all("td")
        if len(cells) >= 4:
            rows.append(
                {
                    "dev": text_of(cells[0]),
                    "address": text_of(cells[1]),
                    "network": text_of(cells[2]),
                    "netmask": text_of(cells[3]),
                }
            )
    return rows


def parse_detail_sections(host_div) -> dict:
    details = {}
    current_title = None

    for child in host_div.find_all(recursive=False):
        if child.name in {"h4", "h5"}:
            current_title = text_of(child)
        elif child.name == "div" and current_title:
            table = child.find("table", recursive=False)
            if current_title == "Network":
                net_info_table = child.find("table", class_="net_info")
                network_info = table_to_mapping(net_info_table)
                if net_info_table is not None:
                    for row in net_info_table.find_all("tr", recursive=False):
                        cells = row.find_all(["th", "td"], recursive=False)
                        if len(cells) >= 2:
                            key = text_of(cells[0])
                            if key in {"All IPv4", "All IPv6"}:
                                network_info[key] = ", ".join(lines_of(cells[1]))
                network_info["IPv4 Networks"] = parse_networks(child)
                details[current_title] = network_info
            else:
                details[current_title] = table_to_mapping(table)

    return details


def parse_inventory_json(path: Path) -> list[MachineCreate]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if detect_json_source_kind(data) == "packages":
        raise ValueError("This JSON file only contains package facts. Use the package import flow instead.")
    machines = []

    for host_name, host_data in data.items():
        facts = host_data.get("ansible_facts", {})
        packages, packages_provided = parse_packages(facts)
        default_ipv4 = facts.get("ansible_default_ipv4", {}) or {}
        ipv4_list = facts.get("ansible_all_ipv4_addresses", []) or []
        ipv6_list = facts.get("ansible_all_ipv6_addresses", []) or []
        distribution = facts.get("ansible_distribution", "") or ""
        distribution_version = facts.get("ansible_distribution_version", "") or ""
        os_name = " ".join(part for part in [distribution, distribution_version] if part).strip() or "Unknown"
        uptime_seconds = int(facts.get("ansible_uptime_seconds", 0) or 0)
        unreachable = bool(host_data.get("unreachable", False))

        details = {
            "General": {
                "Node name": facts.get("ansible_nodename", "") or facts.get("ansible_fqdn", "") or host_name,
                "Virtualization role": facts.get("ansible_virtualization_role", ""),
                "Virtualization type": facts.get("ansible_virtualization_type", ""),
            },
            "Hardware": {
                "Vendor": facts.get("ansible_system_vendor", ""),
                "Product name": facts.get("ansible_product_name", ""),
                "Product serial": facts.get("ansible_product_serial", ""),
                "Architecture": facts.get("ansible_architecture", ""),
                "Processor type": facts.get("ansible_processor", [""])[-1] if facts.get("ansible_processor") else "",
                "Processor virtual CPUs": facts.get("ansible_processor_vcpus", 0),
                "Mem total mb": facts.get("ansible_memtotal_mb", 0),
            },
            "Operating System": {
                "Distribution": distribution,
                "Distribution version": distribution_version,
                "Kernel": facts.get("ansible_kernel", ""),
                "Date time": (facts.get("ansible_date_time") or {}).get("iso8601", ""),
            },
            "Network": {
                "Hostname": facts.get("ansible_hostname", ""),
                "Domain": facts.get("ansible_domain", ""),
                "FQDN": facts.get("ansible_fqdn", ""),
                "All IPv4": ", ".join(ipv4_list),
                "All IPv6": ", ".join(ipv6_list),
                "IPv4 Networks": [],
            },
        }

        machines.append(
            MachineCreate(
                name=host_data.get("name", host_name),
                os_name=os_name,
                kernel=facts.get("ansible_kernel", "") or "",
                cpu_type=(facts.get("ansible_processor", [""])[-1] if facts.get("ansible_processor") else ""),
                vcpus=int(facts.get("ansible_processor_vcpus", 0) or 0),
                ram_gib=round((float(facts.get("ansible_memtotal_mb", 0) or 0) / 1024), 1),
                nr_of_ifaces=int(len(facts.get("ansible_interfaces", []) or [])),
                product_name=facts.get("ansible_product_name", "") or "",
                hostname=facts.get("ansible_hostname", "") or "",
                fqdn=facts.get("ansible_fqdn", "") or "",
                domain=facts.get("ansible_domain", "") or "",
                vendor=facts.get("ansible_system_vendor", "") or "",
                architecture=facts.get("ansible_architecture", "") or "",
                machine_type=infer_machine_type(
                    facts.get("ansible_virtualization_role", "") or "",
                    facts.get("ansible_virtualization_type", "") or "",
                    facts.get("ansible_product_name", "") or "",
                ),
                ipv4=default_ipv4.get("address", "") or ", ".join(ipv4_list),
                ipv6=", ".join(ipv6_list),
                reachability="Unreachable" if unreachable else "Reachable",
                uptime_text=format_uptime(uptime_seconds) if uptime_seconds else "",
                vulnerability_status="Unknown",
                details_json=details,
                packages=packages,
                packages_provided=packages_provided,
            )
        )

    return machines


def parse_overview_html(path: Path) -> list[MachineCreate]:
    soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")

    host_table = soup.find("table", id="host_overview_tbl")
    if host_table is None:
        return []

    summary_rows = {}
    for row in host_table.select("tbody tr"):
        cells = row.find_all("td")
        if len(cells) != 8:
            continue
        name = text_of(cells[0])
        summary_rows[name] = {
            "name": name,
            "os_name": text_of(cells[1]),
            "kernel": text_of(cells[2]),
            "cpu_type": text_of(cells[3]),
            "vcpus": int(float(text_of(cells[4]) or 0)),
            "ram_gib": float(text_of(cells[5]) or 0),
            "nr_of_ifaces": int(float(text_of(cells[6]) or 0)),
            "product_name": text_of(cells[7]),
        }

    machine_payloads = []
    hosts_root = soup.find("div", id="hosts")
    if hosts_root is None:
        return [MachineCreate(**row) for row in summary_rows.values()]

    for heading in hosts_root.find_all("h3", attrs={"data-host-name": True}):
        name = heading.get("data-host-name")
        if name not in summary_rows:
            continue

        host_div = heading.find_next_sibling("div", class_="collapsable")
        details = parse_detail_sections(host_div) if host_div else {}
        general = details.get("General", {})
        hardware = details.get("Hardware", {})
        network = details.get("Network", {})

        machine_payloads.append(
            MachineCreate(
                **summary_rows[name],
                hostname=network.get("Hostname", ""),
                fqdn=network.get("FQDN", general.get("Node name", "")),
                domain=network.get("Domain", ""),
                vendor=hardware.get("Vendor", ""),
                architecture=hardware.get("Architecture", ""),
                machine_type=infer_machine_type(
                    general.get("Virtualization role", ""),
                    general.get("Virtualization type", ""),
                    summary_rows[name]["product_name"],
                ),
                ipv4=network.get("All IPv4", ""),
                ipv6=network.get("All IPv6", ""),
                reachability="Reachable" if network.get("All IPv4", "") else "Unknown",
                uptime_text="",
                vulnerability_status="Unknown",
                details_json=details,
            )
        )

    return machine_payloads


def load_machines_from_source(path: Path) -> list[MachineCreate]:
    return parse_inventory_json(path) if path.suffix.lower() == ".json" else parse_overview_html(path)


def parse_package_inventory_json(path: Path) -> dict[str, list[InstalledPackageCreate]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if detect_json_source_kind(data) == "unknown":
        raise ValueError("Unsupported JSON structure for package import.")

    package_inventory: dict[str, list[InstalledPackageCreate]] = {}
    for host_name, host_data in data.items():
        if not isinstance(host_data, dict):
            continue
        facts = host_data.get("ansible_facts", {})
        if not isinstance(facts, dict):
            continue
        packages, packages_provided = parse_packages(facts)
        if packages_provided:
            package_inventory[host_data.get("name", host_name)] = packages
    return package_inventory
