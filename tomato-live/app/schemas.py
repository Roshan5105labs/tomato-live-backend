from typing import Annotated, Literal
from decimal import Decimal
from pydantic import BaseModel, Field, AliasChoices, model_validator

class Point(BaseModel):
    lat: float = Field(ge=-85.05112878, le=85.05112878, validation_alias=AliasChoices("lat", "latitude"))
    lng: float = Field(ge=-180, le=180, validation_alias=AliasChoices("lng", "lon", "longitude"))

class CreateOrder(BaseModel):
    restaurant_id: str = Field(min_length=1, max_length=36)
    customer_id: str | None = None
    total: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    delivery_location: Point | None = Field(default=None, validation_alias=AliasChoices("delivery_location", "dropoff", "destination", "customer_location", "delivery"))
    delivery_lat: float | None = None
    delivery_lng: float | None = None
    items: list[dict] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def normalize(self):
        if self.delivery_lat is not None or self.delivery_lng is not None:
            if self.delivery_lat is None or self.delivery_lng is None or self.delivery_location is not None:
                raise ValueError("Supply one complete delivery location")
            self.delivery_location = Point(lat=self.delivery_lat, lng=self.delivery_lng)
        self.delivery_lat = self.delivery_lng = None
        return self

class StatusUpdate(BaseModel):
    status: Literal["PLACED","ACCEPTED","READY","PICKED_UP","DELIVERED","CANCELLED"] = Field(validation_alias=AliasChoices("status", "new_status"))

class EvalActors(BaseModel):
    riders: int = Field(ge=0, le=500)
    restaurants: int = Field(ge=0, le=500)
    customers: int = Field(ge=0, le=500)
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=20)

class Login(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)

class SupportRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=36)
    question: str = Field(min_length=1, max_length=1000, validation_alias=AliasChoices("question", "message"))

class PaymentData(BaseModel):
    order_id: str = Field(min_length=1, max_length=36)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)

class PaymentEventInput(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    type: Literal["payment.succeeded"]
    data: PaymentData
