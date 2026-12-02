"""Import prerequisites only; feature flags keep the repository defaults.

No .env is created or edited. Actual database/provider dependencies must be
replaced by each test fixture; localhost port 1 is deliberately unreachable.
"""
import os

os.environ.setdefault('DATABASE_URL', 'postgresql+asyncpg://fixture:fixture@127.0.0.1:1/agecare_test_unreachable')
os.environ.setdefault('JWT_SECRET', 'synthetic-pytest-only-key-not-a-production-secret')
