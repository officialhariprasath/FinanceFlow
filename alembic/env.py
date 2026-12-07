from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

from dotenv import load_dotenv
import os

from backend.app.database.base import Base

# Import all models so Alembic can detect them
from backend.app.models.finance_owner import FinanceOwner
from backend.app.models.customer import Customer
from backend.app.models.loan import Loan
from backend.app.models.payment import Payment
from backend.app.models.capital_account import CapitalAccount
from backend.app.models.capital_transaction import CapitalTransaction
from backend.app.models.profit_account import ProfitAccount
from backend.app.models.profit_transaction import ProfitTransaction
from backend.app.models.loan_schedule import LoanSchedule
from backend.app.models.payment_allocation import PaymentAllocation
from backend.app.models.agent import Agent
from backend.app.models.agent_wallet import AgentWallet
from backend.app.models.agent_ledger_entry import AgentLedgerEntry
from backend.app.models.agent_settlement import AgentSettlement
from backend.app.models.settlement_payment_allocation import SettlementPaymentAllocation
from backend.app.models.agent_customer_assignment import AgentCustomerAssignment
from backend.app.models.financeflow_extended import Expense, AuditLog, Notification, LoanWriteOff
from backend.app.models.owner_cash_account import OwnerCashAccount, OwnerCashTransaction
from backend.app.models.email_otp import EmailOtp
from backend.app.models.loan_renewal import LoanRenewal
from backend.app.models.finance_settings import FinanceSettings
from backend.app.models.loan_approval import LoanApprovalRequest

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

load_dotenv()

from backend.app.core.config import normalize_database_url

database_url = normalize_database_url(os.getenv("DATABASE_URL"))
if database_url:
    database_url = database_url.replace("%", "%%")

config.set_main_option(
    "sqlalchemy.url",
    database_url or "",
)

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:

    #Run migrations in 'online' mode.
    
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
