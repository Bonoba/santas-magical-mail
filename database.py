"""SQLite for local use; PostgreSQL for a durable hosted database."""
import sqlite3

class Result:
    def __init__(self, cursor, inserted=None):
        self.cursor = cursor
        self.lastrowid = inserted if inserted is not None else getattr(cursor, 'lastrowid', None)
    def fetchone(self):
        return self.cursor.fetchone()
    def fetchall(self):
        return self.cursor.fetchall()

class Database:
    def __init__(self, target):
        self.postgres = target.startswith(('postgres://','postgresql://'))
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row
            self.conn = psycopg.connect(target, row_factory=dict_row, connect_timeout=15)
            self.conn.execute('SET search_path TO senior_hustle')
        else:
            self.conn = sqlite3.connect(target, timeout=15)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute('PRAGMA foreign_keys=ON')
    def execute(self, sql, values=()):
        if self.postgres:
            import psycopg
            sql = sql.replace('?', '%s')
            returning = sql.lstrip().upper().startswith(('INSERT INTO USERS(', 'INSERT INTO JOBS(', 'INSERT INTO COMMUNITY_POSTS('))
            if returning:
                sql += ' RETURNING id'
            try:
                cursor = self.conn.execute(sql, values)
                inserted = cursor.fetchone()['id'] if returning else None
                return Result(cursor, inserted)
            except psycopg.IntegrityError as error:
                self.conn.rollback()
                raise sqlite3.IntegrityError('Database constraint failed') from error
        return Result(self.conn.execute(sql, values))
    def initialize(self, schema):
        if self.postgres:
            self.conn.execute('CREATE SCHEMA IF NOT EXISTS senior_hustle')
            schema = schema.replace('INTEGER PRIMARY KEY', 'SERIAL PRIMARY KEY')
            schema = schema.replace('DEFAULT CURRENT_TIMESTAMP', 'DEFAULT (CURRENT_TIMESTAMP::text)')
            for statement in schema.split(';'):
                if statement.strip():
                    self.conn.execute(statement)
            # The web app uses its server-side DB credential. No public client access.
            for table in ('users','jobs','messages','attempts','boost_orders','community_posts','community_messages','member_blocks','community_reports'):
                self.conn.execute('ALTER TABLE '+table+' ENABLE ROW LEVEL SECURITY')
        else:
            self.conn.executescript(schema)
        self.conn.commit()
    def commit(self):
        self.conn.commit()
    def close(self):
        self.conn.close()
