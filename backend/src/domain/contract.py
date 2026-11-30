"""Input contract for 苗圃周转育苗盘跨区调拨."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-nursery-trays-hurdle'
TITLE = '苗圃周转育苗盘跨区调拨'
METHOD = '两部时序短缺模型（Logistic + 位移 Poisson，右删失闭棚重构）'
TEAM = '青箬苗圃三分区日配料组'
WORKFLOW = '每天闭棚盘点可回用育苗盘和次日移栽单。低峰连续几天不缺盘，交叉排苗会突然出现较大缺口，旧台账以周均值装车，常在用不到的分区卸盘。'
DOWNSTREAM = '把逐日发生短缺的概率、发生后的估计盘数和受共享存量约束的调拨建议交接给发料员。'
RESOURCE = 'nursery-tray-balances'
SAMPLE_FILE = 'qingruo-tray-rotation-60d.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    day: int = Field(ge=0, le=10000)
    pool: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    planned_trays: int = Field(ge=0, le=500)
    ready_trays: int = Field(ge=0, le=500)
    shortage_trays: int = Field(ge=0, le=300)
    observed: int = Field(ge=0, le=1)
    # 闭棚调拨后的分区实收盘数；分区未签收时按整车签收数反推。
    received_trays: int = Field(default=0, ge=0, le=500)
    # 分区是否已签收；整日各分区一致，未签收的日子须给整车签收数。
    signed: int = Field(default=1, ge=0, le=1)
    # 当日整车签收总数；分区未签收时，各区实收之和必须等于它。
    vehicle_received_trays: int | None = Field(default=None, ge=0, le=1500)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    reserve_probability: float = Field(0.45, ge=0.25, le=0.8)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
