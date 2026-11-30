"""Connectivity probe for an existing remote PostgreSQL. No storage or DDL."""
import argparse
import ipaddress
import os

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def connection_url(value):
    url = make_url(value)
    if url.drivername not in ('postgresql', 'postgresql+psycopg') or not url.host or not url.database:
        raise ValueError('Нужен URL существующей удалённой PostgreSQL')
    if url.host.lower() in ('localhost', 'db', 'host.docker.internal'):
        raise ValueError('Локальная БД отключена для этого инструмента')
    try:
        address = ipaddress.ip_address(url.host)
    except ValueError:
        address = None
    if address and (address.is_loopback or address.is_unspecified):
        raise ValueError('Локальная БД отключена для этого инструмента')
    if url.query.get('sslmode', 'verify-full') not in ('require', 'verify-ca', 'verify-full'):
        raise ValueError('Для удалённой БД требуется TLS')
    return url.set(drivername='postgresql+psycopg').update_query_dict(
        {'sslmode': url.query.get('sslmode', 'verify-full')})


def probe(value):
    engine = create_engine(connection_url(value), connect_args={'connect_timeout': 5})
    try:
        with engine.connect() as connection:
            connection.execute(text('SET TRANSACTION READ ONLY'))
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            return connection.execute(text('SELECT 1')).scalar_one() == 1
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    value = os.environ.get('REMOTE_DATABASE_URL')
    if not value:
        parser.exit(2, 'Не задан REMOTE_DATABASE_URL. Развёртывание и локальное хранение отключены.\n')
    try:
        success = probe(value)
    except Exception:
        # Never print connection URLs, credentials or driver exception details.
        parser.exit(2, 'Соединение не установлено. Проверьте URL, TLS, доступ и реквизиты.\n')
    if not success:
        parser.exit(2, 'Проверка соединения не прошла.\n')
    print('Удалённая БД доступна. Таблицы не создавались, данные не записывались.')


if __name__ == '__main__':
    main()
