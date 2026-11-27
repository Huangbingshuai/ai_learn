import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from app.db import User


def test_existing_balance_survives_shop_migration():
    url = os.getenv('QINGZHI_TEST_DATABASE_URL',
                    'postgresql+psycopg://qingzhi:qingzhi-local@127.0.0.1:55432/qingzhi_test')
    schema = f'test_{uuid4().hex}'
    control = create_engine(url)
    with control.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={'options': f'-csearch_path={schema}'})
    config = Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))
    try:
        with engine.begin() as connection:
            config.attributes['connection'] = connection
            command.upgrade(config, '0018_model_call_cached_tokens')
            user_id = uuid4()
            connection.execute(text('INSERT INTO users (id, app_id, openid, coin_balance) '
                                    'VALUES (:id, :app, :openid, :balance)'),
                               {'id': user_id, 'app': 'test', 'openid': 'before', 'balance': 75})
            record_id = uuid4()
            connection.execute(text("INSERT INTO records (id, attempt_id, user_id, topic_title, "
                                    "completed_at, total_questions, correct_count, takeaways, answers) "
                                    "VALUES (:id, :attempt, :user, '旧记录', now(), 12, 10, '[]', '[]')"),
                               {'id': record_id, 'attempt': uuid4(), 'user': user_id})
            command.upgrade(config, '0019_coin_shop')
            outfit_redemption_id = uuid4()
            connection.execute(text("UPDATE users SET equipped_outfit = 'lin' WHERE id = :id"),
                               {'id': user_id})
            connection.execute(text("INSERT INTO owned_outfits (user_id, item_id, created_at) "
                                    "VALUES (:user, 'lin', now())"), {'user': user_id})
            connection.execute(text("INSERT INTO outfit_redemptions "
                                    "(id, user_id, item_id, item_name, price, balance_after, "
                                    "idempotency_key, created_at) "
                                    "VALUES (:id, :user, 'lin', '小林同学', 80, 75, 'old-buy', now())"),
                               {'id': outfit_redemption_id, 'user': user_id})
            command.upgrade(config, 'head')
            row = connection.execute(text('SELECT coin_balance, equipped_outfit, equipped_background '
                                          'FROM users WHERE id = :id'),
                                     {'id': user_id}).one()
            assert tuple(row) == (75, 'lin', None)
            assert connection.execute(text('SELECT item_id FROM owned_outfits WHERE user_id = :id'),
                                      {'id': user_id}).scalar_one() == 'lin'
            assert connection.execute(text('SELECT id FROM outfit_redemptions WHERE user_id = :id'),
                                      {'id': user_id}).scalar_one() == outfit_redemption_id
            assert connection.execute(text('SELECT count(*) FROM owned_backgrounds')).scalar_one() == 0
            assert connection.execute(text('SELECT count(*) FROM background_redemptions')).scalar_one() == 0
            history = connection.execute(text('SELECT topic_title, correct_count FROM records WHERE id = :id'),
                                         {'id': record_id}).one()
            assert tuple(history) == ('旧记录', 10)
    finally:
        engine.dispose()
        with control.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        control.dispose()


def test_downgrade_rejects_existing_redemption(client, login, database):
    headers = login()
    user_id = client.get('/v1/me', headers=headers).json()['userId']
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 100
    assert client.post('/v1/shop/redemptions', headers={**headers, 'Idempotency-Key': 'purchased'},
                       json={'itemId': 'lin', 'expectedPrice': 80}).status_code == 200
    config = Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))
    with database.kw['bind'].connect() as connection:
        config.attributes['connection'] = connection
        transaction = connection.begin()
        with pytest.raises(RuntimeError, match='商城兑换记录必须保留'):
            command.downgrade(config, '0018_model_call_cached_tokens')
        transaction.rollback()
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 20
