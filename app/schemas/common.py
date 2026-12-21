from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

CurrencyCode = Literal["EUR", "ZAR"]

from app.models.enums import (
    BudgetCategory,
    BudgetTxType,
    IssueCategory,
    IssuePriority,
    IssueStatus,
    RefuelType,
    TripType,
    UserRole,
    VehicleStatus,
)


class OnboardingVehicleIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    make: str = Field(default="Fiat", min_length=1, max_length=80)
    model: str = Field(default="Panda", min_length=1, max_length=80)
    plate: str = Field(min_length=3, max_length=24)
    current_odometer: int = Field(default=0, ge=0)


class OnboardingBootstrapIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr | None = None
    org_name: str = Field(default="Servizio Civile Universale", min_length=2, max_length=150)
    project_name: str = Field(default="Gestione Flotta Volontari", min_length=2, max_length=150)
    create_initial_vehicles: bool = True
    vehicles: list[OnboardingVehicleIn] | None = None


class UserCreateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr | None = None
    role: UserRole = UserRole.VOLUNTEER
    budget_ids: list[int] = Field(default_factory=list)

    @field_validator("email", mode="before")
    @classmethod
    def _empty_email_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class UserUpdateIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    email: EmailStr | None = None
    role: UserRole | None = None
    is_active: bool | None = None
    budget_ids: list[int] | None = None

    @field_validator("email", mode="before")
    @classmethod
    def _empty_email_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    full_name: str
    email: str | None = None
    role: UserRole
    is_active: bool
    created_at: datetime
    budget_ids: list[int] = Field(default_factory=list)
    budget_names: list[str] = Field(default_factory=list)
    default_budget_id: int | None = None


class VehicleCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    make: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=80)
    plate: str = Field(min_length=3, max_length=24)
    current_odometer: int = Field(default=0, ge=0)
    status: VehicleStatus = VehicleStatus.AVAILABLE
    insurance_expiry: date | None = None
    inspection_expiry: date | None = None
    rental_start_date: date | None = None
    rental_end_date: date | None = None
    rental_daily_km_limit: int | None = Field(default=None, ge=1, le=5000)
    rental_start_odometer: int | None = Field(default=None, ge=0)
    replaces_vehicle_id: int | None = None
    rental_rollover_km_override: int | None = Field(default=None, ge=-1000000, le=1000000)
    budget_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator(
        "rental_start_date",
        "rental_end_date",
        "rental_daily_km_limit",
        "rental_start_odometer",
        "replaces_vehicle_id",
        "rental_rollover_km_override",
        mode="before",
    )
    @classmethod
    def _empty_rental_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class VehicleUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    make: str | None = Field(default=None, min_length=1, max_length=80)
    model: str | None = Field(default=None, min_length=1, max_length=80)
    plate: str | None = Field(default=None, min_length=3, max_length=24)
    current_odometer: int | None = Field(default=None, ge=0)
    status: VehicleStatus | None = None
    insurance_expiry: date | None = None
    inspection_expiry: date | None = None
    rental_start_date: date | None = None
    rental_end_date: date | None = None
    rental_daily_km_limit: int | None = Field(default=None, ge=1, le=5000)
    rental_start_odometer: int | None = Field(default=None, ge=0)
    replaces_vehicle_id: int | None = None
    rental_rollover_km_override: int | None = Field(default=None, ge=-1000000, le=1000000)
    budget_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None

    @field_validator(
        "rental_start_date",
        "rental_end_date",
        "rental_daily_km_limit",
        "rental_start_odometer",
        "replaces_vehicle_id",
        "rental_rollover_km_override",
        mode="before",
    )
    @classmethod
    def _empty_rental_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class VehicleReplaceIn(BaseModel):
    swap_date: date | None = None
    old_final_odometer: int | None = Field(default=None, ge=0)
    archive_old_vehicle: bool = True
    mode: Literal["create", "link"] = "create"
    new_name: str | None = Field(default=None, min_length=2, max_length=100)
    new_make: str | None = Field(default=None, min_length=1, max_length=80)
    new_model: str | None = Field(default=None, min_length=1, max_length=80)
    new_plate: str | None = Field(default=None, min_length=3, max_length=24)
    new_start_odometer: int | None = Field(default=None, ge=0)
    new_insurance_expiry: date | None = None
    new_inspection_expiry: date | None = None
    new_budget_id: int | None = None
    new_notes: str | None = Field(default=None, max_length=2000)
    target_vehicle_id: int | None = None
    new_daily_km_limit: int | None = Field(default=None, ge=1, le=5000)
    rollover_km_override: int | None = Field(default=None, ge=-1000000, le=1000000)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator(
        "swap_date",
        "old_final_odometer",
        "new_name",
        "new_make",
        "new_model",
        "new_plate",
        "new_start_odometer",
        "new_insurance_expiry",
        "new_inspection_expiry",
        "new_budget_id",
        "new_notes",
        "target_vehicle_id",
        "new_daily_km_limit",
        "rollover_km_override",
        "notes",
        mode="before",
    )
    @classmethod
    def _empty_replace_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class VehicleDocumentIn(BaseModel):
    title: str = Field(min_length=2, max_length=150)
    doc_type: str = Field(default="ALTRO", min_length=2, max_length=50)
    expiry_date: date | None = None
    media_file_id: int | None = None
    notes: str | None = Field(default=None, max_length=1000)


class TripStartIn(BaseModel):
    vehicle_id: int
    driver_id: int | None = None
    start_odometer: int = Field(ge=0)
    trip_type: TripType
    origin: str = Field(default="Sede", min_length=1, max_length=200)
    destination: str = Field(min_length=1, max_length=200)
    passenger_ids: list[int] = Field(default_factory=list)
    start_photo_id: int | None = None
    budget_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)
    convoy_id: int | None = None
    create_convoy: bool = False
    convoy_name: str | None = Field(default=None, max_length=150)


class TripDriverUpdateIn(BaseModel):
    driver_id: int


class TripStopIn(BaseModel):
    current_odometer: int = Field(ge=0)
    next_destination: str = Field(min_length=1, max_length=200)
    next_trip_type: TripType
    next_driver_id: int | None = None
    next_passenger_ids: list[int] = Field(default_factory=list)
    photo_id: int | None = None
    budget_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)
    convoy_id: int | None = None


class TripEndIn(BaseModel):
    end_odometer: int = Field(ge=0)
    end_photo_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)
    issue_category: IssueCategory | None = None
    issue_description: str | None = Field(default=None, max_length=2000)
    issue_priority: IssuePriority = IssuePriority.MEDIUM


class RetroactiveSegmentIn(BaseModel):
    driver_id: int | None = None
    trip_type: TripType
    origin: str = Field(default="Sede", min_length=1, max_length=200)
    destination: str = Field(min_length=1, max_length=200)
    start_odometer: int = Field(ge=0)
    end_odometer: int = Field(ge=0)
    passenger_ids: list[int] = Field(default_factory=list)
    budget_id: int | None = None
    convoy_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)


class ConvoyCarStartIn(BaseModel):
    vehicle_id: int
    driver_id: int
    start_odometer: int = Field(ge=0)
    passenger_ids: list[int] = Field(default_factory=list)
    start_photo_id: int | None = None
    budget_id: int | None = None


class ConvoyStartIn(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    trip_type: TripType = TripType.PERSONAL
    origin: str = Field(default="Sede", min_length=1, max_length=200)
    destination: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    cars: list[ConvoyCarStartIn] = Field(min_length=2)


class ConvoyLinkIn(BaseModel):
    segment_ids: list[int] = Field(min_length=1)
    convoy_id: int | None = None
    name: str | None = Field(default=None, max_length=150)
    notes: str | None = Field(default=None, max_length=2000)


class TripRetroactiveIn(BaseModel):
    vehicle_id: int
    driver_id: int | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    segments: list[RetroactiveSegmentIn] = Field(min_length=1)
    start_photo_id: int | None = None
    end_photo_id: int | None = None
    notes: str | None = Field(default=None, max_length=2000)


class TripUpdateIn(BaseModel):
    driver_id: int | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=2000)
    start_photo_id: int | None = None
    end_photo_id: int | None = None
    clear_start_photo: bool = False
    clear_end_photo: bool = False
    segments: list[RetroactiveSegmentIn] | None = None


class TripCancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


class TripForceCloseIn(BaseModel):
    end_odometer: int = Field(ge=0)
    reason: str = Field(min_length=3, max_length=1000)


class AnomalyReconstructIn(BaseModel):
    driver_id: int | None = None
    trip_type: TripType = TripType.WORK
    destination: str = Field(default="Ricostruzione amministrativa", max_length=200)
    passenger_ids: list[int] = Field(default_factory=list)
    resolution_notes: str = Field(min_length=3, max_length=1000)
    dismiss: bool = False


class RefuelCreateIn(BaseModel):
    vehicle_id: int
    payer_id: int | None = None
    odometer: int = Field(ge=0)
    amount_eur: Decimal | None = Field(default=None, gt=0)
    amount: Decimal | None = Field(default=None, gt=0)
    currency: CurrencyCode = "EUR"
    exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    liters: Decimal = Field(gt=0)
    refuel_type: RefuelType
    refuel_date: datetime | None = None
    receipt_photo_id: int | None = None
    budget_id: int | None = None
    notes: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _validate_amount_present(self) -> "RefuelCreateIn":
        if self.amount is None and self.amount_eur is None:
            raise ValueError("Specificare amount o amount_eur")
        return self


class RefuelRectifyIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)
    void_only: bool = False
    new_payer_id: int | None = None
    new_odometer: int | None = Field(default=None, ge=0)
    new_amount_eur: Decimal | None = Field(default=None, gt=0)
    new_amount: Decimal | None = Field(default=None, gt=0)
    new_currency: CurrencyCode | None = None
    new_exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    new_liters: Decimal | None = Field(default=None, gt=0)
    new_refuel_type: RefuelType | None = None
    new_refuel_date: datetime | None = None
    new_notes: str | None = Field(default=None, max_length=1000)


class SettlementCreateIn(BaseModel):
    from_user_id: int
    to_user_id: int
    amount_eur: Decimal | None = Field(default=None, gt=0)
    amount: Decimal | None = Field(default=None, gt=0)
    currency: CurrencyCode = "EUR"
    exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    payment_method: str = Field(default="Bonifico / Contanti", min_length=2, max_length=60)
    budget_id: int | None = None
    notes: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_amount_present(self) -> "SettlementCreateIn":
        if self.amount is None and self.amount_eur is None:
            raise ValueError("Specificare amount o amount_eur")
        return self


class SettlementCancelIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class AccountingAdjustmentIn(BaseModel):
    user_id: int
    amount_eur: Decimal | None = Field(default=None, gt=0)
    amount: Decimal | None = Field(default=None, gt=0)
    currency: CurrencyCode = "EUR"
    exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    description: str = Field(min_length=3, max_length=300)
    budget_id: int | None = None

    @model_validator(mode="after")
    def _validate_amount_present(self) -> "AccountingAdjustmentIn":
        if self.amount is None and self.amount_eur is None:
            raise ValueError("Specificare amount o amount_eur")
        return self


class IssueCreateIn(BaseModel):
    vehicle_id: int
    category: IssueCategory
    priority: IssuePriority = IssuePriority.MEDIUM
    description: str = Field(min_length=3, max_length=2000)
    photo_id: int | None = None


class IssueUpdateIn(BaseModel):
    priority: IssuePriority | None = None
    status: IssueStatus | None = None
    admin_notes: str | None = Field(default=None, max_length=2000)


class SettingsUpdateIn(BaseModel):
    settings: dict[str, Any]


class BudgetCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    category: BudgetCategory = BudgetCategory.GENERAL
    group_name: str | None = Field(default=None, max_length=100)
    allocated_amount_eur: Decimal | None = Field(default=None, ge=0)
    allocated_amount: Decimal | None = Field(default=None, ge=0)
    currency: CurrencyCode = "EUR"
    exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    vehicle_id: int | None = None
    vehicle_ids: list[int] | None = None
    period_start: date | None = None
    period_end: date | None = None
    alert_threshold_pct: int = Field(default=80, ge=1, le=100)
    auto_track_work_costs: bool = False
    auto_track_members_personal: bool = False
    member_ids: list[int] = Field(default_factory=list)
    notes: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _ensure_allocated_default(self) -> "BudgetCreateIn":
        if self.allocated_amount is None and self.allocated_amount_eur is None:
            self.allocated_amount_eur = Decimal("0.00")
        return self


class BudgetUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    category: BudgetCategory | None = None
    group_name: str | None = Field(default=None, max_length=100)
    allocated_amount_eur: Decimal | None = Field(default=None, ge=0)
    allocated_amount: Decimal | None = Field(default=None, ge=0)
    currency: CurrencyCode | None = None
    exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    vehicle_id: int | None = None
    vehicle_ids: list[int] | None = None
    period_start: date | None = None
    period_end: date | None = None
    alert_threshold_pct: int | None = Field(default=None, ge=1, le=100)
    auto_track_work_costs: bool | None = None
    auto_track_members_personal: bool | None = None
    member_ids: list[int] | None = None
    notes: str | None = Field(default=None, max_length=1000)
    is_active: bool | None = None


class BudgetTxCreateIn(BaseModel):
    tx_type: BudgetTxType
    amount_eur: Decimal | None = Field(default=None, gt=0)
    amount: Decimal | None = Field(default=None, gt=0)
    currency: CurrencyCode = "EUR"
    exchange_rate_zar_per_eur: Decimal | None = Field(default=None, gt=0)
    description: str = Field(min_length=2, max_length=300)
    vehicle_id: int | None = None
    tx_date: datetime | None = None

    @model_validator(mode="after")
    def _validate_amount_present(self) -> "BudgetTxCreateIn":
        if self.amount is None and self.amount_eur is None:
            raise ValueError("Specificare amount o amount_eur")
        return self


class MediaReviewIn(BaseModel):
    review_status: Literal["PENDING", "VERIFIED", "FLAGGED"]
    review_notes: str | None = Field(default=None, max_length=500)


class PushSubscribeKeysIn(BaseModel):
    p256dh: str = Field(min_length=16, max_length=255)
    auth: str = Field(min_length=8, max_length=128)


class PushSubscribeIn(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2000)
    keys: PushSubscribeKeysIn


class PushUnsubscribeIn(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2000)
