from enum import Enum


class UserRole(str, Enum):
    ADMIN = "admin"
    VOLUNTEER = "volunteer"


class VehicleStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    IN_USE = "IN_USE"
    MAINTENANCE = "MAINTENANCE"
    UNAVAILABLE = "UNAVAILABLE"


class TripType(str, Enum):
    WORK = "WORK"
    PERSONAL = "PERSONAL"
    UNATTRIBUTED = "UNATTRIBUTED"


class TripStatus(str, Enum):
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FORCE_CLOSED = "FORCE_CLOSED"


class SegmentStatus(str, Enum):
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class CostStatus(str, Enum):
    PROVISIONAL = "PROVISIONAL"
    CONSOLIDATED = "CONSOLIDATED"
    ANOMALY = "ANOMALY"
    CANCELLED = "CANCELLED"


class RefuelType(str, Enum):
    FULL = "FULL"
    PARTIAL = "PARTIAL"


class RefuelStatus(str, Enum):
    ACTIVE = "ACTIVE"
    RECTIFIED = "RECTIFIED"
    VOIDED = "VOIDED"


class CycleStatus(str, Enum):
    OPEN = "OPEN"
    CONSOLIDATED = "CONSOLIDATED"
    ANOMALY = "ANOMALY"


class LedgerEntryType(str, Enum):
    FUEL_ADVANCE = "FUEL_ADVANCE"
    PERSONAL_CONSUMPTION = "PERSONAL_CONSUMPTION"
    WORK_CONSUMPTION = "WORK_CONSUMPTION"
    REIMBURSEMENT = "REIMBURSEMENT"
    SETTLEMENT_OUT = "SETTLEMENT_OUT"
    SETTLEMENT_IN = "SETTLEMENT_IN"
    COMMON_FUND_DEPOSIT = "COMMON_FUND_DEPOSIT"
    REVERSAL = "REVERSAL"


class IssueCategory(str, Enum):
    DAMAGE = "DAMAGE"
    MECHANICAL = "MECHANICAL"
    WARNING_LIGHT = "WARNING_LIGHT"
    TIRES = "TIRES"
    CLEANING = "CLEANING"
    OTHER = "OTHER"


class IssuePriority(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class IssueStatus(str, Enum):
    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class AnomalyStatus(str, Enum):
    OPEN = "OPEN"
    RECONSTRUCTED = "RECONSTRUCTED"
    DISMISSED = "DISMISSED"


class NotificationSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class BudgetCategory(str, Enum):
    WORK_FUEL = "WORK_FUEL"
    PERSONAL_POOL = "PERSONAL_POOL"
    MAINTENANCE = "MAINTENANCE"
    GENERAL = "GENERAL"


class BudgetTxType(str, Enum):
    EXPENSE = "EXPENSE"
    TOP_UP = "TOP_UP"
