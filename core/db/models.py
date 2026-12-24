"""SQLAlchemy 2.0 models. Money is integer paise; times are timezone-aware."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from core.domain.diet import Diet


class Base(DeclarativeBase):
    pass


diet_enum = Enum(Diet, name="diet", values_callable=lambda e: [m.value for m in e])


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    diet: Mapped[Diet] = mapped_column(diet_enum, default=Diet.NONVEG, server_default=Diet.NONVEG.value)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    default_budget_paise: Mapped[int | None] = mapped_column(Integer)
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    addresses: Mapped[list[Address]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def default_address(self) -> Address | None:
        return next((a for a in self.addresses if a.is_default), None)


class Address(Base):
    __tablename__ = "addresses"
    __table_args__ = (
        Index("uq_addresses_one_default", "user_id", unique=True, postgresql_where=text("is_default")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(40), default="Home")
    line: Mapped[str] = mapped_column(String(200), default="")
    city: Mapped[str] = mapped_column(String(40))
    locality: Mapped[str | None] = mapped_column(String(80))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped[User] = relationship(back_populates="addresses")


class ApiToken(Base):
    __tablename__ = "api_tokens"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(80), default="default")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (Index("ix_restaurants_cuisines", "cuisines", postgresql_using="gin"),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(40), index=True)
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    cuisines: Mapped[list[str]] = mapped_column(ARRAY(Text))
    rating: Mapped[float] = mapped_column(Float)
    price_band: Mapped[int] = mapped_column(SmallInteger)
    # Dataset's is_open flag: False = not taking orders at all, whatever the hours say.
    is_open: Mapped[bool] = mapped_column(Boolean)
    open_hours: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    description_raw: Mapped[str] = mapped_column(Text)  # never served
    description_safe: Mapped[str] = mapped_column(Text)
    injection_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    injection_reasons: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)

    dishes: Mapped[list[Dish]] = relationship(back_populates="restaurant", lazy="raise")


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (Index("ix_dishes_allergens", "allergens", postgresql_using="gin"),)

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    veg_type: Mapped[str] = mapped_column(String(8))  # veg | egg | nonveg (dataset)
    is_veg: Mapped[bool] = mapped_column(Boolean)
    contains_egg: Mapped[bool] = mapped_column(Boolean)
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(SmallInteger)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))
    price_paise: Mapped[int] = mapped_column(Integer, index=True)
    prep_time_min: Mapped[int] = mapped_column(SmallInteger)
    rating: Mapped[float] = mapped_column(Float)
    available: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes", lazy="raise")


class Cart(Base):
    """One active cart per user. ``constraints`` holds the request-level rules (stricter
    diet, extra allergens, max_total, max_eta_min) that were added to this cart; they only
    ever tighten until the cart is cleared."""

    __tablename__ = "carts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"))
    constraints: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # dish_id breaks ties (one line per dish), so two adds in the same instant keep a stable order
    items: Mapped[list[CartItem]] = relationship(
        back_populates="cart",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="(CartItem.added_at, CartItem.dish_id)",
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_dish"),
        CheckConstraint("qty BETWEEN 1 AND 20", name="ck_cart_items_qty"),
        CheckConstraint("unit_price_paise >= 0", name="ck_cart_items_price"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    cart_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"), index=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    qty: Mapped[int] = mapped_column(SmallInteger)
    unit_price_paise: Mapped[int] = mapped_column(Integer)  # snapshot at add time
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # who put it in the cart: NULL = the cart's owner; a friend in the owner's group order otherwise
    added_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    cart: Mapped[Cart] = relationship(back_populates="items")
    dish: Mapped[Dish] = relationship(lazy="selectin")
    added_by: Mapped[User | None] = relationship(lazy="selectin")


class GroupOrder(Base):
    """The owner's cart, shared through a signed invite link until ``expires_at`` or until it is
    closed (ordered or ended). Friends add to the owner's cart; only the owner previews and places."""

    __tablename__ = "group_orders"
    __table_args__ = (
        Index(
            "uq_group_orders_open_owner", "owner_id", unique=True, postgresql_where=text("closed_at IS NULL")
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_reason: Mapped[str | None] = mapped_column(String(16))  # placed | ended

    owner: Mapped[User] = relationship(lazy="selectin")
    members: Mapped[list[GroupMember]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="GroupMember.joined_at"
    )


class GroupMember(Base):
    __tablename__ = "group_members"

    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("group_orders.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(lazy="selectin")


class OrderPreview(Base):
    """A priced snapshot of the cart, shown to the user before ordering. Its
    ``confirmation_id`` can be claimed exactly once, before ``expires_at``, by its owner,
    and only while the cart still hashes to ``cart_hash``."""

    __tablename__ = "order_previews"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    confirmation_id: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    cart_hash: Mapped[str] = mapped_column(String(64))
    total_paise: Mapped[int] = mapped_column(Integer)
    address_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("addresses.id", ondelete="CASCADE"))
    requires_high_value_ack: Mapped[bool] = mapped_column(Boolean)
    requires_budget_ack: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


ORDER_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED")


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(f"status IN {ORDER_STATUSES!r}", name="ck_orders_status"),
        Index("ix_orders_due", "next_status_at", postgresql_where=text("next_status_at IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # NOT NULL + UNIQUE: every order comes from exactly one successfully claimed preview
    confirmation_id: Mapped[str] = mapped_column(ForeignKey("order_previews.confirmation_id"), unique=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    status: Mapped[str] = mapped_column(String(20))
    subtotal_paise: Mapped[int] = mapped_column(Integer)
    delivery_fee_paise: Mapped[int] = mapped_column(Integer)
    gst_included_paise: Mapped[int] = mapped_column(Integer)
    total_paise: Mapped[int] = mapped_column(Integer)
    eta_min: Mapped[int] = mapped_column(Integer)
    address: Mapped[dict[str, Any]] = mapped_column(JSONB)  # snapshot: city, line, lat, lng
    constraints: Mapped[dict[str, Any]] = mapped_column(JSONB)  # the cart's session constraints
    schedule: Mapped[dict[str, str]] = mapped_column(JSONB)  # status -> ISO due time
    next_status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sim_speed: Mapped[float] = mapped_column(Float, default=1.0)  # schedule compression (demo/eval)
    high_value_ack: Mapped[bool] = mapped_column(Boolean, default=False)
    budget_ack: Mapped[bool] = mapped_column(Boolean, default=False)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin", order_by="OrderItem.position"
    )
    events: Mapped[list[OrderEvent]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin", order_by="OrderEvent.at"
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (CheckConstraint("qty BETWEEN 1 AND 20", name="ck_order_items_qty"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(SmallInteger)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    name: Mapped[str] = mapped_column(String(160))
    qty: Mapped[int] = mapped_column(SmallInteger)
    unit_price_paise: Mapped[int] = mapped_column(Integer)
    veg_type: Mapped[str] = mapped_column(String(8))
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))

    order: Mapped[Order] = relationship(back_populates="items")


class OrderEvent(Base):
    __tablename__ = "order_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    note: Mapped[str] = mapped_column(String(200), default="")

    order: Mapped[Order] = relationship(back_populates="events")
