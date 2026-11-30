from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import event, select

from app.db import BackgroundRedemption, OutfitRedemption, OwnedBackground, OwnedOutfit, User


def test_coin_shop_redemption_and_owned_equipping(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.scalar(select(User).where(User.id == user_id)).coin_balance = 100

    shop = client.get('/v1/shop', headers=headers)
    assert shop.status_code == 200
    assert shop.json()['coinBalance'] == 100
    # Keep the existing outfit fields intact while exposing the new background fields.
    assert shop.json()['equippedItemId'] is None
    assert shop.json()['items']
    assert shop.json()['equippedBackgroundId'] is None
    assert [(item['id'], item['price']) for item in shop.json()['backgrounds']] == [
        ('morning', 60), ('garden', 60),
    ]
    item = next(item for item in shop.json()['items'] if item['price'] == 80)
    body = {'itemId': item['id'], 'expectedPrice': 80}
    request_headers = {**headers, 'Idempotency-Key': 'redemption-one'}
    first = client.post('/v1/shop/redemptions', headers=request_headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['coinBalance'] == 20
    assert client.post('/v1/shop/redemptions', headers=request_headers, json=body).json() == first.json()
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 20
    equipped = client.put('/v1/me/equipped-outfit', headers=headers, json={'itemId': item['id']})
    assert equipped.status_code == 200
    assert equipped.json()['equippedItemId'] == item['id']
    assert client.get('/v1/shop', headers=login('device-123456')).json()['equippedItemId'] == item['id']
    other = login('device-999999')
    assert client.put('/v1/me/equipped-outfit', headers=other, json={'itemId': item['id']}).status_code == 409
    assert client.put('/v1/me/equipped-outfit', headers=headers, json={'itemId': None}).json()['equippedItemId'] is None


def test_coin_shop_rejects_insufficient_balance_and_changed_price(client, login):
    headers = login()
    shop = client.get('/v1/shop', headers=headers).json()
    item = next(item for item in shop['items'] if item['price'] == 80)
    response = client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'poor'},
                           json={'itemId': item['id'], 'expectedPrice': 80})
    assert response.status_code == 409
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 0
    response = client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'stale'},
                           json={'itemId': item['id'], 'expectedPrice': 79})
    assert response.status_code == 409


def test_same_key_cannot_be_reused_for_another_item(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 300
    key = {**headers, 'Idempotency-Key': 'same-request'}
    assert client.post('/v1/shop/redemptions', headers=key,
                       json={'itemId': 'lin', 'expectedPrice': 80}).status_code == 200
    conflict = client.post('/v1/shop/redemptions', headers=key,
                           json={'itemId': 'chen', 'expectedPrice': 120})
    assert conflict.status_code == 409
    assert conflict.json()['code'] == 'IDEMPOTENCY_CONFLICT'
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 220


def test_concurrent_redemptions_cannot_overspend(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 160

    def redeem(item):
        item_id, price = item
        return client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': item_id},
                           json={'itemId': item_id, 'expectedPrice': price})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(redeem, [('lin', 80), ('chen', 120)]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] in (40, 80)


def test_concurrent_retry_uses_one_redemption(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 100

    def redeem(_):
        return client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'same'},
                           json={'itemId': 'lin', 'expectedPrice': 80})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(redeem, range(2)))
    assert [response.status_code for response in results] == [200, 200]
    assert results[0].json() == results[1].json()
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 20


def test_removed_item_remains_available_to_owner(client, login, database, monkeypatch):
    from app.api.shop import CATALOG

    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 100
    assert client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'buy'},
                       json={'itemId': 'lin', 'expectedPrice': 80}).status_code == 200
    monkeypatch.setitem(CATALOG['lin'], 'available', False)
    assert any(item['id'] == 'lin' for item in client.get('/v1/shop', headers=headers).json()['items'])
    stranger = login('device-999999')
    assert not any(item['id'] == 'lin' for item in client.get('/v1/shop', headers=stranger).json()['items'])
    blocked = client.post('/v1/shop/redemptions', headers={**stranger, 'Idempotency-Key': 'removed'},
                          json={'itemId': 'lin', 'expectedPrice': 80})
    assert blocked.status_code == 409
    assert blocked.json()['code'] == 'ITEM_UNAVAILABLE'
    assert client.put('/v1/me/equipped-outfit', headers=headers, json={'itemId': 'lin'}).status_code == 200


def test_failed_redemption_rolls_back_balance_and_ownership(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 100

    def fail_insert(_mapper, _connection, _target):
        raise RuntimeError('simulated write failure')

    event.listen(OutfitRedemption, 'before_insert', fail_insert)
    try:
        response = client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'fail'},
                               json={'itemId': 'lin', 'expectedPrice': 80})
        assert response.status_code == 500
    finally:
        event.remove(OutfitRedemption, 'before_insert', fail_insert)
    with database() as db:
        assert db.get(User, user_id).coin_balance == 100
        assert db.get(OwnedOutfit, (user_id, 'lin')) is None


def test_new_request_for_owned_item_does_not_charge_again(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 200
    body = {'itemId': 'lin', 'expectedPrice': 80}
    assert client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'one'}, json=body).status_code == 200
    response = client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'two'}, json=body)
    assert response.status_code == 409
    assert response.json()['code'] == 'ALREADY_OWNED'
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 120


def test_background_redemption_and_equipping_are_independent_from_outfit(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 200

    shop = client.get('/v1/shop', headers=headers).json()
    assert shop['equippedBackgroundId'] is None
    assert [(item['id'], item['price']) for item in shop['backgrounds']] == [
        ('morning', 60), ('garden', 60),
    ]
    assert client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'outfit'},
                       json={'itemId': 'lin', 'expectedPrice': 80}).status_code == 200
    assert client.put('/v1/me/equipped-outfit', headers=headers,
                      json={'itemId': 'lin'}).json()['equippedItemId'] == 'lin'

    redemption_headers = {**headers, 'Idempotency-Key': 'background-morning'}
    body = {'itemId': 'morning', 'expectedPrice': 60}
    first = client.post('/v1/shop/background-redemptions', headers=redemption_headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['coinBalance'] == 60
    assert client.post('/v1/shop/background-redemptions', headers=redemption_headers,
                       json=body).json() == first.json()
    equipped = client.put('/v1/me/equipped-background', headers=headers, json={'itemId': 'morning'})
    assert equipped.status_code == 200
    assert equipped.json()['equippedBackgroundId'] == 'morning'

    refreshed = client.get('/v1/shop', headers=login('device-123456')).json()
    assert refreshed['equippedItemId'] == 'lin'
    assert refreshed['equippedBackgroundId'] == 'morning'
    assert refreshed['coinBalance'] == 60
    assert next(item for item in refreshed['backgrounds'] if item['id'] == 'morning')['owned']
    assert next(item for item in refreshed['backgrounds'] if item['id'] == 'morning')['equipped']
    assert client.put('/v1/me/equipped-background', headers=headers,
                      json={'itemId': None}).json()['equippedBackgroundId'] is None
    assert client.get('/v1/shop', headers=headers).json()['equippedItemId'] == 'lin'


def test_background_redemption_checks_price_balance_and_ownership(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 59

    insufficient = client.post('/v1/shop/background-redemptions',
                               headers={**headers, 'Idempotency-Key': 'too-poor'},
                               json={'itemId': 'garden', 'expectedPrice': 60})
    assert insufficient.status_code == 409
    assert insufficient.json()['code'] == 'INSUFFICIENT_COINS'
    stale = client.post('/v1/shop/background-redemptions',
                        headers={**headers, 'Idempotency-Key': 'stale-bg'},
                        json={'itemId': 'garden', 'expectedPrice': 59})
    assert stale.status_code == 409
    assert stale.json()['code'] == 'PRICE_CHANGED'
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 59

    with database.begin() as db:
        db.get(User, user_id).coin_balance = 120
    body = {'itemId': 'garden', 'expectedPrice': 60}
    assert client.post('/v1/shop/background-redemptions',
                       headers={**headers, 'Idempotency-Key': 'garden-one'}, json=body).status_code == 200
    duplicate = client.post('/v1/shop/background-redemptions',
                            headers={**headers, 'Idempotency-Key': 'garden-two'}, json=body)
    assert duplicate.status_code == 409
    assert duplicate.json()['code'] == 'ALREADY_OWNED'
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 60


def test_background_idempotency_conflict_and_account_isolation(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 120
    key = {**headers, 'Idempotency-Key': 'shared-key'}
    assert client.post('/v1/shop/background-redemptions', headers=key,
                       json={'itemId': 'morning', 'expectedPrice': 60}).status_code == 200
    conflict = client.post('/v1/shop/background-redemptions', headers=key,
                           json={'itemId': 'garden', 'expectedPrice': 60})
    assert conflict.status_code == 409
    assert conflict.json()['code'] == 'IDEMPOTENCY_CONFLICT'
    stranger = login('device-999999')
    rejected = client.put('/v1/me/equipped-background', headers=stranger,
                          json={'itemId': 'morning'})
    assert rejected.status_code == 409
    assert rejected.json()['code'] == 'BACKGROUND_NOT_OWNED'
    assert client.get('/v1/shop', headers=stranger).json()['equippedBackgroundId'] is None


def test_background_redemption_rolls_back_on_record_failure(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 100

    def fail_insert(_mapper, _connection, _target):
        raise RuntimeError('simulated background write failure')

    event.listen(BackgroundRedemption, 'before_insert', fail_insert)
    try:
        response = client.post('/v1/shop/background-redemptions',
                              headers={**headers, 'Idempotency-Key': 'background-fail'},
                              json={'itemId': 'morning', 'expectedPrice': 60})
        assert response.status_code == 500
    finally:
        event.remove(BackgroundRedemption, 'before_insert', fail_insert)
    with database() as db:
        assert db.get(User, user_id).coin_balance == 100
        assert db.get(OwnedBackground, (user_id, 'morning')) is None
