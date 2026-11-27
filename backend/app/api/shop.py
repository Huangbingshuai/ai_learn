from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import DB, CurrentUser, IdempotencyKey
from app.api.errors import ApiError, not_found
from app.db import OutfitRedemption, OwnedOutfit, User, utcnow

router = APIRouter()
CATALOG = {
    "lin": {"name": "小林同学", "price": 80},
    "chen": {"name": "小辰同学", "price": 120},
    "yue": {"name": "小悦同学", "price": 160},
}


class ShopItem(BaseModel):
    id: str
    name: str
    price: int
    owned: bool
    equipped: bool


class ShopView(BaseModel):
    coinBalance: int
    equippedItemId: str | None
    items: list[ShopItem]


class RedeemRequest(BaseModel):
    itemId: str = Field(min_length=1, max_length=64)
    expectedPrice: int = Field(ge=0)


class RedemptionView(BaseModel):
    itemId: str
    price: int
    coinBalance: int


class EquipRequest(BaseModel):
    itemId: str | None = Field(max_length=64)


class EquipView(BaseModel):
    equippedItemId: str | None


@router.get("/shop")
def get_shop(db: DB, user_id: CurrentUser) -> ShopView:
    user = db.get(User, user_id)
    if user is None:
        raise not_found()
    owned = set(db.scalars(select(OwnedOutfit.item_id).where(OwnedOutfit.user_id == user_id)))
    return ShopView(coinBalance=user.coin_balance, equippedItemId=user.equipped_outfit, items=[
        ShopItem(id=key, name=value['name'], price=value['price'], owned=key in owned,
                 equipped=user.equipped_outfit == key) for key, value in CATALOG.items()
        if value.get('available', True) or key in owned
    ])


@router.post("/shop/redemptions")
def redeem(body: RedeemRequest, db: DB, user_id: CurrentUser,
           idempotency_key: IdempotencyKey) -> RedemptionView:
    with db.begin():
        user = db.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise not_found()
        previous = db.scalar(select(OutfitRedemption).where(
            OutfitRedemption.user_id == user_id, OutfitRedemption.idempotency_key == idempotency_key))
        if previous:
            if (previous.item_id, previous.price) != (body.itemId, body.expectedPrice):
                raise ApiError(409, 'IDEMPOTENCY_CONFLICT', '请求已用于其他兑换。')
            return RedemptionView(itemId=previous.item_id, price=previous.price, coinBalance=previous.balance_after)
        item = CATALOG.get(body.itemId)
        if not item or not item.get('available', True):
            raise ApiError(409, 'ITEM_UNAVAILABLE', '商品已下架，请刷新商城。')
        if item['price'] != body.expectedPrice:
            raise ApiError(409, 'PRICE_CHANGED', '价格已变化，请刷新后确认。')
        if db.get(OwnedOutfit, (user_id, body.itemId)):
            raise ApiError(409, 'ALREADY_OWNED', '你已经拥有这套角色。')
        if user.coin_balance < item['price']:
            raise ApiError(409, 'INSUFFICIENT_COINS', '金币不足，继续学习积攒金币吧。')
        user.coin_balance -= item['price']
        now = utcnow()
        db.add(OwnedOutfit(user_id=user_id, item_id=body.itemId, created_at=now))
        db.add(OutfitRedemption(user_id=user_id, item_id=body.itemId, item_name=item['name'],
                                price=item['price'], balance_after=user.coin_balance,
                                idempotency_key=idempotency_key, created_at=now))
        return RedemptionView(itemId=body.itemId, price=item['price'], coinBalance=user.coin_balance)


@router.put('/me/equipped-outfit')
def equip(body: EquipRequest, db: DB, user_id: CurrentUser) -> EquipView:
    with db.begin():
        user = db.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise not_found()
        if body.itemId is not None and not db.get(OwnedOutfit, (user_id, body.itemId)):
            raise ApiError(409, 'OUTFIT_NOT_OWNED', '请先兑换这套角色。')
        user.equipped_outfit = body.itemId
        return EquipView(equippedItemId=user.equipped_outfit)
