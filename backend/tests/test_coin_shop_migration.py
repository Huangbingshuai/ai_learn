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
            command.upgrade(config, 'head')
            row = connection.execute(text('SELECT coin_balance, equipped_outfit FROM users WHERE id = :id'),
                                     {'id': user_id}).one()
            assert tuple(row) == (75, None)
            assert connection.execute(text('SELECT count(*) FROM owned_outfits')).scalar_one() == 0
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
    with database.kw['bind'].begin() as connection:
        config.attributes['connection'] = connection
        with pytest.raises(RuntimeError, match='商城兑换记录必须保留'):
            command.downgrade(config, '0018_model_call_cached_tokens')
    assert client.get('/v1/me', headers=headers).json()['coinBalance'] == 20
