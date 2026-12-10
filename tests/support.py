"""每个数据库测试类使用独立的临时 PostgreSQL 数据库。"""

import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row

from core import database_dsn
from manage import SAMPLE as SAMPLE
from manage import initialize_schema


class DatabaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        name = f"douban_test_{uuid4().hex}"
        cls.admin = psycopg.connect(database_dsn(), dbname="postgres", autocommit=True)
        cls.addClassCleanup(cls.admin.close)
        cls.admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        cls.addClassCleanup(
            cls.admin.execute, sql.SQL("DROP DATABASE {}").format(sql.Identifier(name))
        )
        cls.test_dsn = make_conninfo(database_dsn(), dbname=name)
        cls.conn = psycopg.Connection[DictRow].connect(
            cls.test_dsn, autocommit=True, row_factory=dict_row
        )
        cls.addClassCleanup(cls.conn.close)
        initialize_schema(cls.conn)
