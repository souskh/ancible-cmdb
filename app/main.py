import csv
import io
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base, engine, get_db
from app.importers import load_machines_from_source, parse_package_inventory_json
from app.models import HostGroup, Machine
from app.schemas import HostGroupCreate, MachineCreate, MachineFilters, MachineRead
from app.services import (
    assign_bulk_machine_groups,
    assign_machine_groups,
    create_group,
    create_machine,
    delete_bulk_machines,
    delete_group,
    delete_machine,
    get_machine,
    list_filter_options,
    list_groups,
    list_machines,
    list_package_filter_options,
    list_package_hosts,
    list_package_summaries,
    package_inventory_stats,
    upsert_machine_packages,
    upsert_machines,
    update_group,
    update_machine,
)


BASE_DIR = Path(__file__).resolve().parent.parent
EXPORTABLE_FIELDS = [
    ("name", "Name"),
    ("os_name", "OS"),
    ("kernel", "Kernel"),
    ("cpu_type", "CPU"),
    ("vcpus", "vCPUs"),
    ("ram_gib", "RAM GiB"),
    ("nr_of_ifaces", "Interfaces"),
    ("product_name", "Product"),
    ("hostname", "Hostname"),
    ("fqdn", "FQDN"),
    ("domain", "Domain"),
    ("vendor", "Vendor"),
    ("architecture", "Architecture"),
    ("machine_type", "Machine type"),
    ("ipv4", "IPv4"),
    ("ipv6", "IPv6"),
    ("reachability", "Reachability"),
    ("uptime_text", "Uptime"),
    ("vulnerability_status", "Vulnerability status"),
    ("groups", "Groups"),
]
DEFAULT_EXPORT_FIELDS = ["name", "os_name", "cpu_type", "vcpus", "ram_gib", "product_name", "groups"]
SORT_OPTIONS = [
    ("name", "Name"),
    ("os_name", "OS"),
    ("cpu_type", "CPU"),
    ("vcpus", "vCPUs"),
    ("ram_gib", "RAM"),
    ("product_name", "Product"),
    ("hostname", "Hostname"),
    ("fqdn", "FQDN"),
    ("vendor", "Vendor"),
    ("machine_type", "Machine type"),
    ("ipv4", "IPv4"),
]

app = FastAPI(title="Inventory Machines App")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def ensure_schema() -> None:
    Base.metadata.create_all(bind=engine)

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "machines" not in tables:
        return

    columns = {column["name"] for column in inspector.get_columns("machines")}
    ddl = {
        "hostname": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS hostname VARCHAR(150) DEFAULT ''",
        "fqdn": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS fqdn VARCHAR(255) DEFAULT ''",
        "domain": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS domain VARCHAR(150) DEFAULT ''",
        "vendor": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS vendor VARCHAR(150) DEFAULT ''",
        "architecture": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS architecture VARCHAR(80) DEFAULT ''",
        "machine_type": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS machine_type VARCHAR(40) DEFAULT 'Unknown'",
        "ipv4": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS ipv4 TEXT DEFAULT ''",
        "ipv6": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS ipv6 TEXT DEFAULT ''",
        "reachability": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS reachability VARCHAR(40) DEFAULT 'Unknown'",
        "uptime_text": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS uptime_text VARCHAR(120) DEFAULT ''",
        "vulnerability_status": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS vulnerability_status VARCHAR(120) DEFAULT 'Unknown'",
        "details_json": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS details_json JSON DEFAULT '{}'::json",
        "notes": "ALTER TABLE machines ADD COLUMN IF NOT EXISTS notes TEXT DEFAULT ''",
    }

    with engine.begin() as connection:
        for column_name, statement in ddl.items():
            if column_name not in columns:
                connection.execute(text(statement))
        connection.execute(text("ALTER TABLE machines ALTER COLUMN ipv4 TYPE TEXT"))
        connection.execute(text("ALTER TABLE machines ALTER COLUMN ipv6 TYPE TEXT"))
        connection.execute(
            text(
                """
                UPDATE machines
                SET machine_type = CASE
                    WHEN lower(coalesce(product_name, '')) LIKE '%vmware%' THEN 'Virtual'
                    WHEN btrim(coalesce(product_name, '')) <> '' THEN 'Physical'
                    ELSE 'Unknown'
                END
                WHERE machine_type IS NULL
                   OR machine_type = ''
                   OR machine_type = 'Unknown'
                """
            )
        )


@app.on_event("startup")
def on_startup() -> None:
    ensure_schema()


def build_filters(
    q: Optional[str] = None,
    os_name: Optional[str] = None,
    product_name: Optional[str] = None,
    cpu_type: Optional[str] = None,
    vendor: Optional[str] = None,
    architecture: Optional[str] = None,
    machine_type: Optional[str] = None,
    hostname: Optional[str] = None,
    fqdn: Optional[str] = None,
    ipv4: Optional[str] = None,
    group_id: Optional[int] = None,
    min_vcpus: Optional[int] = None,
    max_vcpus: Optional[int] = None,
    min_ram_gib: Optional[float] = None,
    max_ram_gib: Optional[float] = None,
    sort_by: str = "name",
    sort_dir: str = "asc",
) -> MachineFilters:
    return MachineFilters(
        q=q,
        os_name=os_name,
        product_name=product_name,
        cpu_type=cpu_type,
        vendor=vendor,
        architecture=architecture,
        machine_type=machine_type,
        hostname=hostname,
        fqdn=fqdn,
        ipv4=ipv4,
        group_id=group_id,
        min_vcpus=min_vcpus,
        max_vcpus=max_vcpus,
        min_ram_gib=min_ram_gib,
        max_ram_gib=max_ram_gib,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )


def export_value(machine: Machine, field: str) -> str:
    if field == "groups":
        return ", ".join(group.name for group in machine.groups)
    return str(getattr(machine, field, ""))


def package_export_value(package_row, field: str) -> str:
    machine = package_row.machine
    values = {
        "package_name": package_row.name,
        "version": package_row.version,
        "release": package_row.release,
        "arch": package_row.arch,
        "source": package_row.source,
        "package_manager": package_row.package_manager,
        "machine_name": machine.name,
        "hostname": machine.hostname,
        "fqdn": machine.fqdn,
        "os_name": machine.os_name,
        "machine_type": machine.machine_type,
        "ipv4": machine.ipv4,
        "groups": ", ".join(group.name for group in machine.groups),
    }
    return str(values.get(field, ""))


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/machines", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/machines/bulk-groups")
def assign_bulk_groups_action(
    machine_ids: list[int] = Form([]),
    group_ids: list[int] = Form([]),
    db: Session = Depends(get_db),
):
    updated = assign_bulk_machine_groups(db, machine_ids, group_ids)
    if updated == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No machines selected.")
    return RedirectResponse(url="/machines", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/machines/bulk-delete")
def delete_bulk_machines_action(
    machine_ids: list[int] = Form([]),
    db: Session = Depends(get_db),
):
    deleted = delete_bulk_machines(db, machine_ids)
    if deleted == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No machines selected.")
    return RedirectResponse(url="/machines", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/machines", response_class=HTMLResponse)
def machines_page(
    request: Request,
    db: Session = Depends(get_db),
):
    filters = build_filters()
    machines = list_machines(db, filters)
    groups = list_groups(db)
    filter_options = list_filter_options(db)
    stats = db.execute(
        select(
            func.count(Machine.id),
            func.coalesce(func.sum(Machine.vcpus), 0),
            func.coalesce(func.sum(Machine.ram_gib), 0.0),
        )
    ).one()
    virtual_machines = [machine for machine in machines if machine.machine_type == "Virtual"]
    physical_machines = [machine for machine in machines if machine.machine_type == "Physical"]
    unknown_machines = [machine for machine in machines if machine.machine_type == "Unknown"]
    chart_data = {
        "counts": {
            "virtual": len(virtual_machines),
            "physical": len(physical_machines),
            "unknown": len(unknown_machines),
        },
        "capacity": {
            "vcpus": {
                "virtual": sum(machine.vcpus for machine in virtual_machines),
                "physical": sum(machine.vcpus for machine in physical_machines),
                "unknown": sum(machine.vcpus for machine in unknown_machines),
            },
            "ram_gib": {
                "virtual": round(sum(machine.ram_gib for machine in virtual_machines), 1),
                "physical": round(sum(machine.ram_gib for machine in physical_machines), 1),
                "unknown": round(sum(machine.ram_gib for machine in unknown_machines), 1),
            },
        },
    }

    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "machines": machines,
            "groups": groups,
            "filter_options": filter_options,
            "exportable_fields": EXPORTABLE_FIELDS,
            "default_export_fields": DEFAULT_EXPORT_FIELDS,
            "sort_options": SORT_OPTIONS,
            "stats": {
                "count": stats[0],
                "virtual_count": len(virtual_machines),
                "physical_count": len(physical_machines),
                "unknown_count": len(unknown_machines),
                "total_vcpus": stats[1],
                "total_ram_gib": round(stats[2], 1),
            },
            "chart_data": chart_data,
        },
    )


@app.get("/machines/new", response_class=HTMLResponse)
def new_machine_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "machine_form.html",
        {
            "request": request,
            "groups": list_groups(db),
            "default_import_path": "/app/invent.json",
            "machine": None,
            "form_action": "/machines",
            "page_title": "Add Host",
            "page_intro": "Create a new node with its technical metadata and optional host groups.",
            "submit_label": "Create host",
            "group_management_enabled": True,
        },
    )


@app.get("/packages", response_class=HTMLResponse)
def packages_page(
    request: Request,
    q: str = "",
    package_manager: str = "",
    os_name: str = "",
    package_name: str = "",
    machine_q: str = "",
    machine_type: str = "",
    selected_version: str = "",
    selected_release: str = "",
    selected_arch: str = "",
    selected_source: str = "",
    selected_pkg_manager: str = "",
    skipped: int = 0,
    db: Session = Depends(get_db),
):
    summaries = list_package_summaries(
        db,
        search=q,
        package_manager=package_manager,
        os_name=os_name,
        machine_type=machine_type,
        limit=300,
    )
    selected_package = package_name.strip()
    package_hosts = list_package_hosts(
        db,
        selected_package,
        machine_q=machine_q,
        os_name=os_name,
        machine_type=machine_type,
        version=selected_version,
        release=selected_release,
        arch=selected_arch,
        source=selected_source,
        package_manager=selected_pkg_manager,
    ) if selected_package else []
    selected_host_count = len({package_row.machine_id for package_row in package_hosts}) if selected_package else 0
    package_stats = package_inventory_stats(db)
    package_filter_options = list_package_filter_options(db)

    return templates.TemplateResponse(
        "packages.html",
        {
            "request": request,
            "summaries": summaries,
            "selected_package": selected_package,
            "package_hosts": package_hosts,
            "selected_host_count": selected_host_count,
            "package_stats": package_stats,
            "package_filter_options": package_filter_options,
            "search_filters": {
                "q": q,
                "package_manager": package_manager,
                "os_name": os_name,
                "machine_q": machine_q,
                "machine_type": machine_type,
                "selected_version": selected_version,
                "selected_release": selected_release,
                "selected_arch": selected_arch,
                "selected_source": selected_source,
                "selected_pkg_manager": selected_pkg_manager,
            },
            "skipped": skipped,
        },
    )


@app.get("/machines/{machine_id}/edit", response_class=HTMLResponse)
def edit_machine_page(request: Request, machine_id: int, db: Session = Depends(get_db)):
    machine = get_machine(db, machine_id)
    if machine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Machine not found.")

    return templates.TemplateResponse(
        "machine_form.html",
        {
            "request": request,
            "groups": list_groups(db),
            "default_import_path": "/app/invent.json",
            "machine": machine,
            "form_action": f"/machines/{machine_id}/edit",
            "page_title": f"Edit {machine.name}",
            "page_intro": "Update machine metadata and host groups.",
            "submit_label": "Save changes",
            "group_management_enabled": True,
        },
    )


@app.get("/groups", response_class=HTMLResponse)
def groups_page(request: Request, db: Session = Depends(get_db)):
    groups = list_groups(db)
    return templates.TemplateResponse(
        "groups.html",
        {
            "request": request,
            "groups": groups,
            "group_management_enabled": True,
        },
    )


@app.get("/machines/{machine_id}", response_class=HTMLResponse)
def machine_detail(request: Request, machine_id: int, db: Session = Depends(get_db)):
    machine = get_machine(db, machine_id)
    if machine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Machine introuvable.")

    return templates.TemplateResponse(
        "machine_detail.html",
        {
            "request": request,
            "machine": machine,
            "groups": list_groups(db),
            "details": machine.details_json or {},
        },
    )


@app.get("/api/machines", response_model=list[MachineRead])
def api_list_machines(
    q: Optional[str] = None,
    os_name: Optional[str] = None,
    product_name: Optional[str] = None,
    cpu_type: Optional[str] = None,
    vendor: Optional[str] = None,
    architecture: Optional[str] = None,
    machine_type: Optional[str] = None,
    hostname: Optional[str] = None,
    fqdn: Optional[str] = None,
    ipv4: Optional[str] = None,
    group_id: Optional[int] = None,
    min_vcpus: Optional[int] = None,
    max_vcpus: Optional[int] = None,
    min_ram_gib: Optional[float] = None,
    max_ram_gib: Optional[float] = None,
    sort_by: str = "name",
    sort_dir: str = "asc",
    db: Session = Depends(get_db),
):
    filters = build_filters(
        q=q,
        os_name=os_name,
        product_name=product_name,
        cpu_type=cpu_type,
        vendor=vendor,
        architecture=architecture,
        machine_type=machine_type,
        hostname=hostname,
        fqdn=fqdn,
        ipv4=ipv4,
        group_id=group_id,
        min_vcpus=min_vcpus,
        max_vcpus=max_vcpus,
        min_ram_gib=min_ram_gib,
        max_ram_gib=max_ram_gib,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    return list_machines(db, filters)


@app.post("/machines")
def create_machine_action(
    name: str = Form(...),
    os_name: str = Form(...),
    kernel: str = Form(""),
    cpu_type: str = Form(""),
    vcpus: int = Form(...),
    ram_gib: float = Form(...),
    nr_of_ifaces: int = Form(0),
    product_name: str = Form(""),
    hostname: str = Form(""),
    fqdn: str = Form(""),
    domain: str = Form(""),
    vendor: str = Form(""),
    architecture: str = Form(""),
    machine_type: str = Form("Unknown"),
    ipv4: str = Form(""),
    ipv6: str = Form(""),
    reachability: str = Form("Unknown"),
    uptime_text: str = Form(""),
    vulnerability_status: str = Form("Unknown"),
    notes: str = Form(""),
    group_ids: list[int] = Form([]),
    db: Session = Depends(get_db),
):
    payload = MachineCreate(
        name=name,
        os_name=os_name,
        kernel=kernel,
        cpu_type=cpu_type,
        vcpus=vcpus,
        ram_gib=ram_gib,
        nr_of_ifaces=nr_of_ifaces,
        product_name=product_name,
        hostname=hostname,
        fqdn=fqdn,
        domain=domain,
        vendor=vendor,
        architecture=architecture,
        machine_type=machine_type,
        ipv4=ipv4,
        ipv6=ipv6,
        reachability=reachability,
        uptime_text=uptime_text,
        vulnerability_status=vulnerability_status,
        notes=notes,
        group_ids=group_ids,
    )

    try:
        machine = create_machine(db, payload)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Machine '{payload.name}' already exists.",
        ) from exc

    return RedirectResponse(url=f"/machines/{machine.id}", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/machines/{machine_id}/edit")
def edit_machine_action(
    machine_id: int,
    name: str = Form(...),
    os_name: str = Form(...),
    kernel: str = Form(""),
    cpu_type: str = Form(""),
    vcpus: int = Form(...),
    ram_gib: float = Form(...),
    nr_of_ifaces: int = Form(0),
    product_name: str = Form(""),
    hostname: str = Form(""),
    fqdn: str = Form(""),
    domain: str = Form(""),
    vendor: str = Form(""),
    architecture: str = Form(""),
    machine_type: str = Form("Unknown"),
    ipv4: str = Form(""),
    ipv6: str = Form(""),
    reachability: str = Form("Unknown"),
    uptime_text: str = Form(""),
    vulnerability_status: str = Form("Unknown"),
    notes: str = Form(""),
    group_ids: list[int] = Form([]),
    db: Session = Depends(get_db),
):
    payload = MachineCreate(
        name=name,
        os_name=os_name,
        kernel=kernel,
        cpu_type=cpu_type,
        vcpus=vcpus,
        ram_gib=ram_gib,
        nr_of_ifaces=nr_of_ifaces,
        product_name=product_name,
        hostname=hostname,
        fqdn=fqdn,
        domain=domain,
        vendor=vendor,
        architecture=architecture,
        machine_type=machine_type,
        ipv4=ipv4,
        ipv6=ipv6,
        reachability=reachability,
        uptime_text=uptime_text,
        vulnerability_status=vulnerability_status,
        notes=notes,
        group_ids=group_ids,
    )

    machine = update_machine(db, machine_id, payload)
    if machine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Machine not found.")

    return RedirectResponse(url=f"/machines/{machine.id}", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/imports/inventory")
def import_inventory_action(
    source_path: str = Form(...),
    db: Session = Depends(get_db),
):
    source = Path(source_path).expanduser().resolve()
    if not source.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Source file not found: {source}")

    try:
        machines = load_machines_from_source(source)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not machines:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No machines found in source file.")

    upsert_machines(db, machines)
    return RedirectResponse(url="/machines", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/imports/packages")
def import_packages_action(
    source_path: str = Form(...),
    db: Session = Depends(get_db),
):
    source = Path(source_path).expanduser().resolve()
    if not source.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Source file not found: {source}")

    try:
        package_inventory = parse_package_inventory_json(source)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not package_inventory:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No package rows found in source file.")

    updated, skipped = upsert_machine_packages(db, package_inventory)
    if updated == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No matching machines found. Import machine inventory first, then import packages.",
        )
    redirect_url = "/packages" if skipped == 0 else f"/packages?skipped={skipped}"
    return RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)


@app.post("/imports/inventory/upload")
def import_inventory_upload_action(
    inventory_file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    filename = inventory_file.filename or ""
    suffix = Path(filename).suffix.lower()
    if suffix not in {".json", ".txt", ".html"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Use .json, .html, or .txt.",
        )

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir="/tmp") as temp_file:
        shutil.copyfileobj(inventory_file.file, temp_file)
        temp_path = Path(temp_file.name)

    try:
        try:
            machines = load_machines_from_source(temp_path)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if not machines:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No machines found in uploaded file.")
        upsert_machines(db, machines)
    finally:
        temp_path.unlink(missing_ok=True)

    return RedirectResponse(url="/machines", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/imports/packages/upload")
def import_packages_upload_action(
    package_file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    filename = package_file.filename or ""
    suffix = Path(filename).suffix.lower()
    if suffix != ".json":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported file type. Use .json.")

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir="/tmp") as temp_file:
        shutil.copyfileobj(package_file.file, temp_file)
        temp_path = Path(temp_file.name)

    try:
        try:
            package_inventory = parse_package_inventory_json(temp_path)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if not package_inventory:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No package rows found in uploaded file.")
        updated, skipped = upsert_machine_packages(db, package_inventory)
        if updated == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No matching machines found. Import machine inventory first, then import packages.",
            )
    finally:
        temp_path.unlink(missing_ok=True)

    redirect_url = "/packages" if skipped == 0 else f"/packages?skipped={skipped}"
    return RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)


@app.post("/machines/{machine_id}/groups")
def assign_machine_groups_action(
    machine_id: int,
    group_ids: list[int] = Form([]),
    db: Session = Depends(get_db),
):
    updated = assign_machine_groups(db, machine_id, group_ids)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Machine not found.")
    return RedirectResponse(url=f"/machines/{machine_id}", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/groups")
def create_group_action(
    name: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    payload = HostGroupCreate(name=name, description=description)
    try:
        create_group(db, payload)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Group '{payload.name}' already exists.",
        ) from exc

    return RedirectResponse(url="/groups", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/groups/{group_id}/edit")
def edit_group_action(
    group_id: int,
    name: str = Form(...),
    description: str = Form(""),
    next_url: str = Form("/groups"),
    db: Session = Depends(get_db),
):
    payload = HostGroupCreate(name=name, description=description)
    try:
        group = update_group(db, group_id, payload)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Group '{payload.name}' already exists.",
        ) from exc

    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found.")

    return RedirectResponse(url=next_url, status_code=status.HTTP_303_SEE_OTHER)


@app.post("/groups/{group_id}/delete")
def delete_group_action(
    group_id: int,
    next_url: str = Form("/groups"),
    db: Session = Depends(get_db),
):
    deleted = delete_group(db, group_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found.")

    return RedirectResponse(url=next_url, status_code=status.HTTP_303_SEE_OTHER)


@app.post("/machines/{machine_id}/delete")
def delete_machine_action(machine_id: int, db: Session = Depends(get_db)):
    deleted = delete_machine(db, machine_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Machine not found.")

    return RedirectResponse(url="/machines", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/packages/export")
def export_package_hosts(
    package_name: str,
    machine_q: str = "",
    os_name: str = "",
    machine_type: str = "",
    selected_version: str = "",
    selected_release: str = "",
    selected_arch: str = "",
    selected_source: str = "",
    selected_pkg_manager: str = "",
    fields: list[str] = Query(
        default=[
            "package_name",
            "version",
            "release",
            "package_manager",
            "machine_name",
            "os_name",
            "ipv4",
        ]
    ),
    db: Session = Depends(get_db),
):
    if not package_name.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Package name is required.")

    allowed_fields = {
        "package_name",
        "version",
        "release",
        "arch",
        "source",
        "package_manager",
        "machine_name",
        "hostname",
        "fqdn",
        "os_name",
        "machine_type",
        "ipv4",
        "groups",
    }
    selected_fields = [field for field in fields if field in allowed_fields] or [
        "package_name",
        "version",
        "release",
        "package_manager",
        "machine_name",
        "os_name",
        "ipv4",
    ]

    package_rows = list_package_hosts(
        db,
        package_name.strip(),
        machine_q=machine_q,
        os_name=os_name,
        machine_type=machine_type,
        version=selected_version,
        release=selected_release,
        arch=selected_arch,
        source=selected_source,
        package_manager=selected_pkg_manager,
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(selected_fields)
    for package_row in package_rows:
        writer.writerow([package_export_value(package_row, field) for field in selected_fields])

    output.seek(0)
    filename = f"package-{package_name.strip().replace(' ', '_')}-hosts.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.get("/export")
def export_machines(
    fields: list[str] = Query(default=DEFAULT_EXPORT_FIELDS),
    q: Optional[str] = None,
    os_name: Optional[str] = None,
    product_name: Optional[str] = None,
    cpu_type: Optional[str] = None,
    vendor: Optional[str] = None,
    architecture: Optional[str] = None,
    hostname: Optional[str] = None,
    fqdn: Optional[str] = None,
    ipv4: Optional[str] = None,
    group_id: Optional[int] = None,
    min_vcpus: Optional[int] = None,
    max_vcpus: Optional[int] = None,
    min_ram_gib: Optional[float] = None,
    max_ram_gib: Optional[float] = None,
    sort_by: str = "name",
    sort_dir: str = "asc",
    machine_ids: list[int] = Query(default=[]),
    db: Session = Depends(get_db),
):
    allowed = {field for field, _label in EXPORTABLE_FIELDS}
    selected_fields = [field for field in fields if field in allowed] or DEFAULT_EXPORT_FIELDS

    filters = build_filters(
        q=q,
        os_name=os_name,
        product_name=product_name,
        cpu_type=cpu_type,
        vendor=vendor,
        architecture=architecture,
        hostname=hostname,
        fqdn=fqdn,
        ipv4=ipv4,
        group_id=group_id,
        min_vcpus=min_vcpus,
        max_vcpus=max_vcpus,
        min_ram_gib=min_ram_gib,
        max_ram_gib=max_ram_gib,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    machines = list_machines(db, filters)
    if machine_ids:
        machine_id_set = set(machine_ids)
        machines = [machine for machine in machines if machine.id in machine_id_set]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(selected_fields)
    for machine in machines:
        writer.writerow([export_value(machine, field) for field in selected_fields])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=machines-export.csv"},
    )
