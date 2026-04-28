from typing import Iterable, Optional

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import HostGroup, Machine
from app.schemas import HostGroupCreate, MachineCreate, MachineFilters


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
    query = select(Machine).options(selectinload(Machine.groups))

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
    return db.scalar(select(Machine).options(selectinload(Machine.groups)).where(Machine.id == machine_id))


def _resolve_groups(db: Session, group_ids: list[int]) -> list[HostGroup]:
    if not group_ids:
        return []
    return db.scalars(select(HostGroup).where(HostGroup.id.in_(group_ids))).all()


def create_machine(db: Session, payload: MachineCreate) -> Machine:
    data = payload.model_dump(exclude={"group_ids"})
    machine = Machine(**data)
    machine.groups = _resolve_groups(db, payload.group_ids)
    db.add(machine)
    db.commit()
    db.refresh(machine)
    return machine


def update_machine(db: Session, machine_id: int, payload: MachineCreate) -> Optional[Machine]:
    machine = db.get(Machine, machine_id)
    if machine is None:
        return None

    data = payload.model_dump(exclude={"group_ids"})
    for key, value in data.items():
        setattr(machine, key, value)
    machine.groups = _resolve_groups(db, payload.group_ids)
    db.commit()
    db.refresh(machine)
    return machine


def create_group(db: Session, payload: HostGroupCreate) -> HostGroup:
    group = HostGroup(**payload.model_dump())
    db.add(group)
    db.commit()
    db.refresh(group)
    return group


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
        data = payload.model_dump(exclude={"group_ids"})
        resolved_groups = _resolve_groups(db, payload.group_ids)
        if existing:
            for key, value in data.items():
                setattr(existing, key, value)
            if resolved_groups:
                existing.groups = resolved_groups
        else:
            machine = Machine(**data)
            machine.groups = resolved_groups
            db.add(machine)
        imported += 1

    db.commit()
    return imported
