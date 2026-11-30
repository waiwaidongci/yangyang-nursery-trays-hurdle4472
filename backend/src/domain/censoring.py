"""闭棚缺盘的右删失重构。

闭棚台账只记调拨 *之后* 的缺盘 ``s``，分区实收调拨盘数记为 ``r``，
原缺盘 ``D = max(0, 调拨前缺口)`` 与记录的关系为 ``s = max(D - r, 0)``：

* ``s > 0``            -> 调拨未补齐，``D = r + s``（精确）；
* ``s = 0 且 r = 0``   -> 无调拨无缺口，``D = 0``（精确）；
* ``s = 0 且 r > 0``   -> 缺口已补齐，只知 ``1 <= D <= r``（右删失，上界为实收）。

分区已签收（``signed=1``）时以分区实收为准；分区未签收的日子，
各区实收之和必须等于整车签收数（``vehicle_received_trays``）。
"""

from collections import defaultdict


class CensoringError(ValueError):
    """重构缺盘时输入不自洽。"""


def _day_rows(rows):
    days = defaultdict(list)
    for row in rows:
        days[row["day"]].append(row)
    return days


def validate_and_bound(rows):
    """校验签收/实收约束，返回每行原缺盘的 ``(下界, 上界)`` 与按日元数据。

    边界以观测行 ``id`` 为键。未来日行不参与重构，仅校验其留空。
    """
    bounds = {}
    day_info = {}
    days = _day_rows(rows)
    batch_has_vehicle = any(row.get("vehicle_received_trays") is not None for row in rows)

    for day in sorted(days):
        todays = sorted(days[day], key=lambda row: row["pool"])
        observed_day = any(row["observed"] for row in todays)
        flags = {int(row["observed"]) for row in todays}
        if len(flags) != 1:
            raise CensoringError(f"Day {day} mixes observed and planned rows across pools.")

        if not observed_day:
            for row in todays:
                if row.get("received_trays") or row.get("vehicle_received_trays") is not None:
                    raise CensoringError(f"Planned day {day} cannot carry receipts or sign-off.")
                if row["shortage_trays"]:
                    raise CensoringError("Future days must have zero in shortage_trays.")
            continue

        signed_values = {int(row.get("signed", 0)) for row in todays}
        if len(signed_values) != 1:
            raise CensoringError(f"Day {day} must be signed by every pool or by none.")
        signed = signed_values.pop()

        vehicle_values = {row.get("vehicle_received_trays") for row in todays}
        if len(vehicle_values) != 1:
            raise CensoringError(f"Day {day} carries conflicting vehicle receipt totals across pools.")
        vehicle = vehicle_values.pop()
        receipts_sum = sum(int(row.get("received_trays", 0)) for row in todays)

        if signed:
            if vehicle is not None and vehicle != receipts_sum:
                raise CensoringError(
                    f"Day {day} vehicle receipts {vehicle} do not match pool receipts {receipts_sum}."
                )
        else:
            if vehicle is None:
                if batch_has_vehicle:
                    raise CensoringError(f"Unsigned day {day} requires the vehicle receipt total.")
            elif vehicle != receipts_sum:
                raise CensoringError(
                    f"Unsigned day {day} pool receipts {receipts_sum} must equal the vehicle "
                    f"signed total {vehicle}."
                )

        day_info[day] = {"signed": signed, "vehicle": vehicle, "receipts_sum": receipts_sum}

        for row in todays:
            received = int(row.get("received_trays", 0))
            residual = int(row["shortage_trays"])
            if received < 0 or residual < 0:
                raise CensoringError(f"Row {row['id']} has negative receipts or shortages.")
            if residual > 0:
                # 未补齐：原缺盘可由实收与残缺口精确反推。
                exact = received + residual
                bounds[row["id"]] = (exact, exact)
            elif received > 0:
                # 已补齐：右删失，只知原缺盘不超过实收。
                bounds[row["id"]] = (1, received)
            else:
                bounds[row["id"]] = (0, 0)

    return bounds, day_info


def reconstruct(rows):
    """生成训练视图：精确行取真值，删失行按实收上界保守插补。

    返回列表与输入观测行等长、同序，元素为
    ``{row, target, lower, upper, positive, censored}``。
    """
    bounds, day_info = validate_and_bound(rows)
    view = []
    for row in rows:
        if not row["observed"]:
            continue
        lower, upper = bounds[row["id"]]
        view.append({
            "row": row,
            "lower": lower,
            "upper": upper,
            # 右删失行以上界作为保守训练目标，避免把缺口系统性估小。
            "target": upper,
            "positive": lower > 0,
            "censored": lower != upper,
        })
    return view, day_info
