from sqlalchemy import (
    Column, Integer, String, Text, DateTime, ForeignKey, JSON, Index, event, inspect, Float, UniqueConstraint, Boolean
)
from sqlalchemy.orm import relationship

from database import Base
from timeutil import utcnow
from payload import strip_file_payloads


class User(Base):
    """Mirrors the USERS array hardcoded in the frontend (clerk / accounts / employee)."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False)          # clerk | accounts | op_head | employee
    display_name = Column(String(100), nullable=False)
    
    # New Profile Fields
    email = Column(String(100), unique=True, nullable=True)
    branch = Column(String(100), nullable=True)
    designation = Column(String(100), nullable=True)
    avatar = Column(Text, nullable=True)
    role_title = Column(String(100), nullable=True)
    
    created_at = Column(DateTime, default=utcnow)


class Expense(Base):
    """
    One row per submitted request, whatever its type (Pooja, Food, Plan Trip, ...).
    `data` stores the type-specific fields as JSON, exactly like the frontend's
    `expense.data` object - this avoids a separate table per expense type.
    """
    __tablename__ = "expenses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    employee_id = Column(String(50), ForeignKey("users.username"), nullable=False, index=True)
    employee_name = Column(String(100), nullable=False)
    type = Column(String(50), nullable=False, index=True)
    data = Column(JSON, nullable=False, default=dict)
    data_lite = Column(JSON, nullable=True)
    status = Column(String(20), nullable=False, default="Pending", index=True)

    created_date = Column(DateTime, default=utcnow)
    submitted_date = Column(DateTime, nullable=True)

    # Decision tracking fields
    decided_by = Column(String(100), nullable=True)
    decided_by_role = Column(String(20), nullable=True)  
    decided_date = Column(DateTime, nullable=True)
    rejection_reason = Column(Text, nullable=True)       

    history = relationship(
        "ExpenseHistory", back_populates="expense",
        cascade="all, delete-orphan", order_by="[ExpenseHistory.at, ExpenseHistory.id]"
    )
    files = relationship("FileAsset", back_populates="expense")


class ExpenseHistory(Base):
    """Audit trail: submitted / edited / approved / rejected / resubmitted, etc."""
    __tablename__ = "expense_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    at = Column(DateTime, default=utcnow)
    by = Column(String(100))
    action = Column(String(255))
    note = Column(Text, nullable=True)

    expense = relationship("Expense", back_populates="history")


class FileAsset(Base):
    """Metadata for an uploaded receipt/photo."""
    __tablename__ = "files"

    id = Column(String(64), primary_key=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=True, index=True)
    field_key = Column(String(50), nullable=True)
    filename = Column(String(255), nullable=False)
    content_type = Column(String(100), nullable=False)
    size = Column(Integer, nullable=False)
    storage_path = Column(String(500), nullable=False)
    uploaded_by = Column(String(50), nullable=True)
    uploaded_at = Column(DateTime, default=utcnow)

    expense = relationship("Expense", back_populates="files")


@event.listens_for(Expense, "before_insert")
def _data_lite_on_insert(mapper, connection, target):
    target.data_lite = strip_file_payloads(target.data)


@event.listens_for(Expense, "before_update")
def _data_lite_on_update(mapper, connection, target):
    if inspect(target).attrs.data.history.has_changes():
        target.data_lite = strip_file_payloads(target.data)

# In models.py
class MonthlyFund(Base):
    __tablename__ = "monthly_funds"

    id = Column(Integer, primary_key=True, index=True)
    year = Column(Integer, nullable=False)
    month = Column(Integer, nullable=False) # 1 to 12
    employee_id = Column(String(50), ForeignKey("users.username"), nullable=False, index=True)
    amount = Column(Float, nullable=False, default=0.0)
    updated_by = Column(String(50))

    __table_args__ = (
        UniqueConstraint("employee_id", "year", "month", name="uq_fund_employee_month"),
    )


class LocationPing(Base):
    """
    One GPS point reported by an employee's phone while a trip is In Progress.
    recorded_at = when the phone measured it (UTC); received_at = when the server stored it.
    """
    __tablename__ = "location_pings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False)
    employee_id = Column(String(50), ForeignKey("users.username"), nullable=False, index=True)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    accuracy = Column(Float, nullable=True)     # metres
    speed = Column(Float, nullable=True)        # metres per second
    recorded_at = Column(DateTime, nullable=False, index=True)
    received_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        Index("ix_location_pings_expense_time", "expense_id", "recorded_at"),
    )


class TripTracking(Base):
    """
    The employee's choice about live tracking for ONE trip. No row = never asked.
    Only trips with allowed = True are tracked, shown on the Live tracking page and accept GPS points.
    """
    __tablename__ = "trip_tracking"

    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), primary_key=True)
    allowed = Column(Boolean, nullable=False)
    decided_at = Column(DateTime, nullable=False, default=utcnow)


class PasswordResetToken(Base):
    """
    One "forgot password" request. The e-mail carries a 6-digit code AND a link token; only keyed
    hashes of them are stored (see password_reset.py). Using either one cancels the other.
    """
    __tablename__ = "password_reset_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    code_hash = Column(String(64), nullable=False)
    link_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")   # wrong-code tries so far
    used_at = Column(DateTime, nullable=True)                                    # set when used OR replaced
    created_at = Column(DateTime, nullable=False, default=utcnow)


EXTRA_INDEXES = [
    Index("ix_expenses_created_date", Expense.created_date),
    Index("ix_expenses_employee_created", Expense.employee_id, Expense.created_date),
]