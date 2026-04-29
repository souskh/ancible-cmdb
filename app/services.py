from typing import Iterable, Optional

from sqlalchemy import Select, distinct, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import HostGroup, InstalledPackage, Machine
from app.schemas import HostGroupCreate, InstalledPackageCreate, MachineCreate, MachineFilters


SORT_FIELDS = {
    "name": Machine.name,
    "os_name": Machine.os_name,
    "kernel": Machine.kernel,
    "cpu_type": Machine.cpu_type,
    "vcpus": Machine.vcpus,
    "ram_gib": Machine.ram_gib,
    "nr_of_ifaces": Machine.nr_of_ifaces,
    "product_name": Machine.product_name,
    "hostname": Machine.hostname,
    "fqdn": Machine.fqdn,
    "vendor": Machine.vendor,
    "architecture": Machine.architecture,
    "machine_type": Machine.machine_type,
    "ipv4": Machine.ipv4,
}


def build_machine_query(filters: MachineFilters) -> Select[tuple[Machine]]:
    query = select(Machine).options(selectinload(Machine.groups), selectinload(Machine.packages))

    if filters.q:
        pattern = f"%{filters.q.strip()}%"
        query = query.where(
            or_(
                Machine.name.ilike(pattern),
                Machine.os_name.ilike(pattern),
                Machine.kernel.ilike(pattern),
                Machine.cpu_type.ilike(pattern),
                Machine.product_name.ilike(pattern),
                Machine.hostname.ilike(pattern),
                Machine.fqdn.ilike(pattern),
                Machine.domain.ilike(pattern),
                Machine.vendor.ilike(pattern),
                Machine.ipv4.ilike(pattern),
            )
        )

    text_filters = {
        "os_name": filters.os_name,
        "product_name": filters.product_name,
        "cpu_type": filters.cpu_type,
        "vendor": filters.vendor,
        "architecture": filters.architecture,
        "machine_type": filters.machine_type,
        "hostname": filters.hostname,
        "fqdn": filters.fqdn,
        "ipv4": filters.ipv4,
    }
    for field_name, field_value in text_filters.items():
        if field_value:
            query = query.where(getattr(Machine, field_name).ilike(f"%{field_value.strip()}%"))

    if filters.group_id is not None:
        query = query.join(Machine.groups).where(HostGroup.id == filters.group_id)

    if filters.min_vcpus is not None:
        query = query.where(Machine.vcpus >= filters.min_vcpus)

    if filters.max_vcpus is not None:
        query = query.where(Machine.vcpus <= filters.max_vcpus)

    if filters.min_ram_gib is not None:
        query = query.where(Machine.ram_gib >= filters.min_ram_gib)

    if filters.max_ram_gib is not None:
        query = query.where(Machine.ram_gib <= filters.max_ram_gib)

    sort_column = SORT_FIELDS.get(filters.sort_by, Machine.name)
    sort_expression = sort_column.desc() if filters.sort_dir == "desc" else sort_column.asc()
    return query.order_by(sort_expression, Machine.name.asc())


def list_machines(db: Session, filters: MachineFilters) -> Iterable[Machine]:
    return db.scalars(build_machine_query(filters)).unique().all()


def list_groups(db: Session) -> Iterable[HostGroup]:
    return db.scalars(select(HostGroup).order_by(HostGroup.name.asc())).all()


def list_filter_options(db: Session) -> dict[str, list[str]]:
    field_map = {
        "os_name": Machine.os_name,
        "product_name": Machine.product_name,
        "cpu_type": Machine.cpu_type,
        "vendor": Machine.vendor,
        "architecture": Machine.architecture,
        "machine_type": Machine.machine_type,
        "hostname": Machine.hostname,
        "fqdn": Machine.fqdn,
        "ipv4": Machine.ipv4,
    }
    options = {}
    for key, column in field_map.items():
        values = db.scalars(
            select(column)
            .where(column.is_not(None))
            .where(func.length(func.trim(column)) > 0)
            .distinct()
            .order_by(column.asc())
        ).all()
        options[key] = values
    return options


def get_machine(db: Session, machine_id: int) -> Optional[Machine]:
    return db.scalar(
        select(Machine)
        .options(selectinload(Machine.groups), selectinload(Machine.packages))
        .where(Machine.id == machine_id)
    )


def _resolve_groups(db: Session, group_ids: list[int]) -> list[HostGroup]:
    if not group_ids:
        return []
    return db.scalars(select(HostGroup).where(HostGroup.id.in_(group_ids))).all()


def _build_packages(payload: MachineCreate) -> list[InstalledPackage]:
    return [InstalledPackage(**package.model_dump()) for package in payload.packages]


def _build_packages_from_list(packages: list[InstalledPackageCreate]) -> list[InstalledPackage]:
    return [InstalledPackage(**package.model_dump()) for package in packages]


def create_machine(db: Session, payload: MachineCreate) -> Machine:
    data = payload.model_dump(exclude={"group_ids", "packages", "packages_provided"})
    machine = Machine(**data)
    machine.groups = _resolve_groups(db, payload.group_ids)
    if payload.packages_provided:
        machine.packages = _build_packages(payload)
    db.add(machine)
    db.commit()
    db.refresh(machine)
    return machine


def update_machine(db: Session, machine_id: int, payload: MachineCreate) -> Optional[Machine]:
    machine = db.get(Machine, machine_id)
    if machine is None:
        return None

    data = payload.model_dump(exclude={"group_ids", "packages", "packages_provided"})
    for key, value in data.items():
        setattr(machine, key, value)
    machine.groups = _resolve_groups(db, payload.group_ids)
    if payload.packages_provided:
        machine.packages = _build_packages(payload)
    db.commit()
    db.refresh(machine)
    return machine


def create_group(db: Session, payload: HostGroupCreate) -> HostGroup:
    group = HostGroup(**payload.model_dump())
    db.add(group)
    db.commit()
    db.refresh(group)
    return group


def update_group(db: Session, group_id: int, payload: HostGroupCreate) -> Optional[HostGroup]:
    group = db.get(HostGroup, group_id)
    if group is None:
        return None

    group.name = payload.name
    group.description = payload.description
    db.commit()
    db.refresh(group)
    return group


def delete_group(db: Session, group_id: int) -> bool:
    group = db.get(HostGroup, group_id)
    if group is None:
        return False

    db.delete(group)
    db.commit()
    return True


def assign_machine_groups(db: Session, machine_id: int, group_ids: list[int]) -> bool:
    machine = db.get(Machine, machine_id)
    if machine is None:
        return False

    machine.groups = _resolve_groups(db, group_ids)
    db.commit()
    return True


def assign_bulk_machine_groups(db: Session, machine_ids: list[int], group_ids: list[int]) -> int:
    if not machine_ids:
        return 0

    machines = db.scalars(select(Machine).where(Machine.id.in_(machine_ids))).all()
    resolved_groups = _resolve_groups(db, group_ids)
    resolved_group_ids = {group.id for group in resolved_groups}
    for machine in machines:
        existing = list(machine.groups)
        existing_ids = {group.id for group in existing}
        machine.groups = existing + [group for group in resolved_groups if group.id not in existing_ids and group.id in resolved_group_ids]

    db.commit()
    return len(machines)


def delete_machine(db: Session, machine_id: int) -> bool:
    machine = db.get(Machine, machine_id)
    if machine is None:
        return False

    db.delete(machine)
    db.commit()
    return True


def delete_bulk_machines(db: Session, machine_ids: list[int]) -> int:
    if not machine_ids:
        return 0

    machines = db.scalars(select(Machine).where(Machine.id.in_(machine_ids))).all()
    for machine in machines:
        db.delete(machine)
    db.commit()
    return len(machines)


def upsert_machines(db: Session, payloads: list[MachineCreate]) -> int:
    imported = 0
    for payload in payloads:
        existing = db.scalar(select(Machine).where(Machine.name == payload.name))
        data = payload.model_dump(exclude={"group_ids", "packages", "packages_provided"})
        resolved_groups = _resolve_groups(db, payload.group_ids)
        if existing:
            for key, value in data.items():
                setattr(existing, key, value)
            if resolved_groups:
                existing.groups = resolved_groups
            if payload.packages_provided:
                existing.packages = _build_packages(payload)
        else:
            machine = Machine(**data)
            machine.groups = resolved_groups
            if payload.packages_provided:
                machine.packages = _build_packages(payload)
            db.add(machine)
        imported += 1

    db.commit()
    return imported


def list_package_summaries(
    db: Session,
    search: str = "",
    package_manager: str = "",
    os_name: str = "",
    machine_type: str = "",
    limit: int = 200,
):
    query = (
        select(
            InstalledPackage.name.label("name"),
            func.count(distinct(InstalledPackage.machine_id)).label("host_count"),
            func.count(InstalledPackage.id).label("install_count"),
        )
        .join(InstalledPackage.machine)
        .group_by(InstalledPackage.name)
    )

    if search:
        query = query.where(InstalledPackage.name.ilike(f"%{search.strip()}%"))
    if package_manager:
        query = query.where(InstalledPackage.package_manager == package_manager)
    if os_name:
        query = query.where(Machine.os_name.ilike(f"%{os_name.strip()}%"))
    if machine_type:
        query = query.where(Machine.machine_type == machine_type)

    query = query.order_by(func.count(distinct(InstalledPackage.machine_id)).desc(), InstalledPackage.name.asc()).limit(limit)
    return db.execute(query).all()


def list_package_hosts(
    db: Session,
    package_name: str,
    machine_q: str = "",
    os_name: str = "",
    machine_type: str = "",
    version: str = "",
    release: str = "",
    arch: str = "",
    source: str = "",
    package_manager: str = "",
):
    query = (
        select(InstalledPackage)
        .options(selectinload(InstalledPackage.machine).selectinload(Machine.groups))
        .join(InstalledPackage.machine)
        .where(InstalledPackage.name == package_name)
        .order_by(Machine.name.asc(), InstalledPackage.version.asc(), InstalledPackage.release.asc())
    )

    if machine_q:
        pattern = f"%{machine_q.strip()}%"
        query = query.where(
            or_(
                Machine.name.ilike(pattern),
                Machine.hostname.ilike(pattern),
                Machine.fqdn.ilike(pattern),
                Machine.ipv4.ilike(pattern),
            )
        )
    if os_name:
        query = query.where(Machine.os_name.ilike(f"%{os_name.strip()}%"))
    if machine_type:
        query = query.where(Machine.machine_type == machine_type)
    if version:
        query = query.where(InstalledPackage.version == version)
    if release:
        query = query.where(InstalledPackage.release == release)
    if arch:
        query = query.where(InstalledPackage.arch == arch)
    if source:
        query = query.where(InstalledPackage.source == source)
    if package_manager:
        query = query.where(InstalledPackage.package_manager == package_manager)

    return db.scalars(query).all()


def list_package_filter_options(db: Session) -> dict[str, list[str]]:
    return {
        "package_managers": db.scalars(
            select(InstalledPackage.package_manager)
            .where(func.length(func.trim(InstalledPackage.package_manager)) > 0)
            .distinct()
            .order_by(InstalledPackage.package_manager.asc())
        ).all(),
        "os_names": db.scalars(
            select(Machine.os_name)
            .join(InstalledPackage.machine)
            .where(func.length(func.trim(Machine.os_name)) > 0)
            .distinct()
            .order_by(Machine.os_name.asc())
        ).all(),
    }


def package_inventory_stats(db: Session) -> dict[str, int]:
    total_rows = db.scalar(select(func.count(InstalledPackage.id))) or 0
    distinct_packages = db.scalar(select(func.count(distinct(InstalledPackage.name)))) or 0
    covered_hosts = db.scalar(select(func.count(distinct(InstalledPackage.machine_id)))) or 0
    return {
        "total_rows": total_rows,
        "distinct_packages": distinct_packages,
        "covered_hosts": covered_hosts,
    }




def upsert_machine_packages(db: Session, package_inventory: dict[str, list[InstalledPackageCreate]]) -> tuple[int, int]:
    updated = 0
    skipped = 0

    for machine_name, packages in package_inventory.items():
        machine = db.scalar(select(Machine).where(Machine.name == machine_name))
        if machine is None:
            skipped += 1
            continue
        machine.packages = _build_packages_from_list(packages)
        updated += 1

    db.commit()
    return updated, skipped
