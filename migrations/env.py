# No logging.config.fileConfig here: it would reset the app's log level when migrate() runs on start.
from alembic import context
from sqlalchemy import create_engine, pool

from app.db import DATABASE_URL, Base

with create_engine(DATABASE_URL, poolclass=pool.NullPool).connect() as connection:
    context.configure(
        connection=connection, target_metadata=Base.metadata, render_as_batch=True
    )
    with context.begin_transaction():
        context.run_migrations()
