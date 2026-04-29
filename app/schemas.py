from typing import Optional

from pydantic import BaseModel, Field


class HostGroupBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=255)


class HostGroupCreate(HostGroupBase):
    pass


class HostGroupRead(HostGroupBase):
    id: int

    class Config:
        from_attributes = True


class InstalledPackageBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    version: str = Field(default="", max_length=120)
    release: str = Field(default="", max_length=120)
    arch: str = Field(default="", max_length=64)
    source: str = Field(default="", max_length=64)
    package_manager: str = Field(default="", max_length=40)


class InstalledPackageCreate(InstalledPackageBase):
    pass


class InstalledPackageRead(InstalledPackageBase):
    id: int

    class Config:
        from_attributes = True


class MachineBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    os_name: str = Field(min_length=1, max_length=120)
    kernel: str = Field(default="", max_length=150)
    cpu_type: str = Field(default="", max_length=255)
    vcpus: int = Field(ge=0)
    ram_gib: float = Field(ge=0)
    nr_of_ifaces: int = Field(ge=0, default=0)
    product_name: str = Field(default="", max_length=150)
    hostname: str = Field(default="", max_length=150)
    fqdn: str = Field(default="", max_length=255)
    domain: str = Field(default="", max_length=150)
    vendor: str = Field(default="", max_length=150)
    architecture: str = Field(default="", max_length=80)
    machine_type: str = Field(default="Unknown", max_length=40)
    ipv4: str = Field(default="")
    ipv6: str = Field(default="")
    reachability: str = Field(default="Unknown", max_length=40)
    uptime_text: str = Field(default="", max_length=120)
    vulnerability_status: str = Field(default="Unknown", max_length=120)
    details_json: dict = Field(default_factory=dict)
    notes: str = ""


class MachineCreate(MachineBase):
    group_ids: list[int] = Field(default_factory=list)
    packages: list[InstalledPackageCreate] = Field(default_factory=list)
    packages_provided: bool = False


class MachineRead(MachineBase):
    id: int
    groups: list[HostGroupRead] = Field(default_factory=list)
    packages: list[InstalledPackageRead] = Field(default_factory=list)

    class Config:
        from_attributes = True


class MachineFilters(BaseModel):
    q: Optional[str] = None
    os_name: Optional[str] = None
    product_name: Optional[str] = None
    cpu_type: Optional[str] = None
    vendor: Optional[str] = None
    architecture: Optional[str] = None
    machine_type: Optional[str] = None
    hostname: Optional[str] = None
    fqdn: Optional[str] = None
    ipv4: Optional[str] = None
    group_id: Optional[int] = Field(default=None, ge=1)
    min_vcpus: Optional[int] = Field(default=None, ge=0)
    max_vcpus: Optional[int] = Field(default=None, ge=0)
    min_ram_gib: Optional[float] = Field(default=None, ge=0)
    max_ram_gib: Optional[float] = Field(default=None, ge=0)
    sort_by: str = "name"
    sort_dir: str = "asc"
