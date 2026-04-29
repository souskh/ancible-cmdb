from sqlalchemy import Column, Float, ForeignKey, Integer, JSON, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


machine_groups = Table(
    "machine_groups",
    Base.metadata,
    Column("machine_id", ForeignKey("machines.id", ondelete="CASCADE"), primary_key=True),
    Column("group_id", ForeignKey("host_groups.id", ondelete="CASCADE"), primary_key=True),
)


class Machine(Base):
    __tablename__ = "machines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    os_name: Mapped[str] = mapped_column(String(120), index=True)
    kernel: Mapped[str] = mapped_column(String(150), default="")
    cpu_type: Mapped[str] = mapped_column(String(255), default="", index=True)
    vcpus: Mapped[int] = mapped_column(Integer)
    ram_gib: Mapped[float] = mapped_column(Float)
    nr_of_ifaces: Mapped[int] = mapped_column(Integer, default=0)
    product_name: Mapped[str] = mapped_column(String(150), default="", index=True)
    hostname: Mapped[str] = mapped_column(String(150), default="", index=True)
    fqdn: Mapped[str] = mapped_column(String(255), default="", index=True)
    domain: Mapped[str] = mapped_column(String(150), default="", index=True)
    vendor: Mapped[str] = mapped_column(String(150), default="", index=True)
    architecture: Mapped[str] = mapped_column(String(80), default="", index=True)
    machine_type: Mapped[str] = mapped_column(String(40), default="Unknown", index=True)
    ipv4: Mapped[str] = mapped_column(Text, default="")
    ipv6: Mapped[str] = mapped_column(Text, default="")
    reachability: Mapped[str] = mapped_column(String(40), default="Unknown", index=True)
    uptime_text: Mapped[str] = mapped_column(String(120), default="")
    vulnerability_status: Mapped[str] = mapped_column(String(120), default="Unknown", index=True)
    details_json: Mapped[dict] = mapped_column(JSON, default=dict)
    notes: Mapped[str] = mapped_column(Text, default="")

    groups: Mapped[list["HostGroup"]] = relationship(
        secondary=machine_groups,
        back_populates="machines",
        lazy="selectin",
    )
    packages: Mapped[list["InstalledPackage"]] = relationship(
        back_populates="machine",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class HostGroup(Base):
    __tablename__ = "host_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    description: Mapped[str] = mapped_column(String(255), default="")

    machines: Mapped[list[Machine]] = relationship(
        secondary=machine_groups,
        back_populates="groups",
        lazy="selectin",
    )


class InstalledPackage(Base):
    __tablename__ = "installed_packages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    machine_id: Mapped[int] = mapped_column(ForeignKey("machines.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    version: Mapped[str] = mapped_column(String(120), default="")
    release: Mapped[str] = mapped_column(String(120), default="")
    arch: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(64), default="")
    package_manager: Mapped[str] = mapped_column(String(40), default="", index=True)

    machine: Mapped[Machine] = relationship(back_populates="packages")
