from uuid import UUID

from fastapi import APIRouter, Depends

from src.enums import Role
from src.schemas.shipments import CorrectionInput, LoadInput, ShipmentCreate
from src.security import current_user, require
from src.services import shipments


router = APIRouter(prefix="/shipments", tags=["Truck loading and corrections"])


@router.post("", status_code=201)
def create_shipment(data: ShipmentCreate, user=Depends(require(Role.ANALYST))):
    return shipments.create(data, user["id"])


@router.post("/{shipment_id}/loads")
def load_trays(shipment_id: UUID, data: LoadInput, user=Depends(require(Role.ANALYST))):
    return shipments.load(shipment_id, data, user["id"])


@router.post("/{shipment_id}/deliveries")
def deliver_trays(shipment_id: UUID, data: LoadInput, user=Depends(require(Role.ANALYST))):
    return shipments.deliver(shipment_id, data, user["id"])


@router.post("/{shipment_id}/corrections")
def correct_history(shipment_id: UUID, data: CorrectionInput, user=Depends(require(Role.ANALYST))):
    return shipments.correct(shipment_id, data, user["id"])


@router.post("/{shipment_id}/resume")
def resume_shipment(shipment_id: UUID, user=Depends(require(Role.ANALYST))):
    return shipments.resume(shipment_id, user["id"])


@router.post("/{shipment_id}/close")
def close_shipment(shipment_id: UUID, user=Depends(require(Role.ANALYST))):
    return shipments.close(shipment_id, user["id"])


@router.get("/{shipment_id}/readback")
def readback(shipment_id: UUID, _user=Depends(current_user)):
    return shipments.readback(shipment_id)
