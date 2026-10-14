import ssl
import unittest

from app.core.database_connection import connection_options


class DatabaseConnectionTests(unittest.TestCase):
    def test_neon_url_preserves_credentials_and_verifies_certificate(self):
        url, args = connection_options(
            "postgresql://test:p%40ss%25word@db.example.com/neondb?sslmode=require&channel_binding=require", True
        )
        self.assertEqual(url.drivername, "postgresql+asyncpg")
        self.assertEqual(url.password, "p@ss%word")
        self.assertNotIn("sslmode", url.query)
        self.assertNotIn("channel_binding", url.query)
        self.assertTrue(args["ssl"].check_hostname)
        self.assertEqual(args["ssl"].verify_mode, ssl.CERT_REQUIRED)

    def test_local_postgres_can_explicitly_disable_ssl(self):
        url, args = connection_options("postgresql+asyncpg://user:pass@localhost/test", False)
        self.assertEqual(url.drivername, "postgresql+asyncpg")
        self.assertEqual(args, {})

    def test_non_postgresql_database_is_rejected(self):
        with self.assertRaises(ValueError):
            connection_options("sqlite:///test.db", True)
