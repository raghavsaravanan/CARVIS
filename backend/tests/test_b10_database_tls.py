# ci-shard: db-9
"""M2 B10: outside local, every database connection uses verified TLS (``db.conninfo``; docs/architecture/09).

The rule is tested without a database. The last tests turn TLS on in the throwaway PostgreSQL 16 server of
``test_b1_migrations.py``, with a certificate from a CA made here, and turn it off again: the server's superuser writes
the two files and reloads the configuration through SQL, so nothing but ``CARVIS_TEST_POSTGRES_URL`` is needed (CI has
no more than that).
"""
from __future__ import annotations

import asyncio
import datetime
import os
import socket
import subprocess
import sys
import time

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import text
from sqlalchemy.engine import make_url

from brain import entries, updates
from db import retention, runtime_login
from db.engine import libpq_conninfo
from settings import (DATABASE_URL_ENV, LOADER_DATABASE_URL_ENV, MIGRATION_DATABASE_URL_ENV, OPERATOR_DATABASE_URL_ENV,
                      DatabaseConfigurationError, load_database_url, load_settings)
from tests.test_b1_migrations import ALEMBIC_INI, BACKEND, admin_url, scratch  # noqa: F401

SECRET = "Sup3rSecretPw"
URL = f"postgresql://user:{SECRET}@"
TLS, GSS = "sslmode", "gssencmode"
LIBPQ = ("PGHOST", "PGHOSTADDR", "PGPORT", "PGSSLMODE", "PGGSSENCMODE", "PGREQUIRESSL", "PGSSLROOTCERT",
         "PGLOADBALANCEHOSTS", "PGSERVICE", "PGSERVICEFILE")

# (the URL after the credentials, libpq's variables, the parameter that the refusal names)
REFUSED = {
    "no_sslmode": ("db.example.test/x", {}, TLS),
    "disable": ("db.example.test/x?sslmode=disable", {}, TLS),
    "require": ("db.example.test/x?sslmode=require", {}, TLS),
    "verify_ca": ("db.example.test/x?sslmode=verify-ca", {}, TLS),
    "PGSSLMODE_is_weak": ("db.example.test/x", {"PGSSLMODE": "require"}, TLS),
    "the_url_wins_over_PGSSLMODE": ("db.example.test/x?sslmode=prefer", {"PGSSLMODE": "verify-full"}, TLS),
    "the_last_sslmode_wins": ("db.example.test/x?sslmode=verify-full&sslmode=disable", {}, TLS),
    "ssl_true_means_require": ("db.example.test/x?ssl=true", {}, TLS),
    "numeric_remote": ("192.0.2.7/x", {}, TLS),
    "numeric_remote_ipv6": ("[2001:db8::7]/x", {}, TLS),
    "any_interface_is_not_loopback": ("0.0.0.0/x", {}, TLS),
    "localhost": ("localhost/x", {}, TLS),
    "localhost_at_a_remote_hostaddr": ("localhost/x?hostaddr=192.0.2.7", {}, TLS),
    "loopback_at_a_remote_hostaddr": ("127.0.0.1/x?hostaddr=192.0.2.7", {}, TLS),
    "loopback_at_a_remote_PGHOSTADDR": ("127.0.0.1/x", {"PGHOSTADDR": "192.0.2.7"}, TLS),
    "socket_at_a_remote_hostaddr": ("/x?host=/tmp&hostaddr=192.0.2.7", {}, TLS),
    "remote_PGHOST": ("/x", {"PGHOST": "db.example.test"}, TLS),
    "host_parameter_wins": ("127.0.0.1/x?host=db.example.test", {}, TLS),
    "loopback_and_remote": ("/x?host=127.0.0.1,db.example.test", {}, TLS),
    "one_of_two_hostaddr_is_remote": ("/x?host=a.test,b.test&hostaddr=127.0.0.1,192.0.2.7", {}, TLS),
    "one_of_two_hostaddr_is_missing": ("/x?host=a.test,b.test&hostaddr=127.0.0.1,", {}, TLS),
    "percent_encoded_host": ("/x?host=127.0.0.1%2Cdb.example.test", {}, TLS),
    "percent_encoded_sslmode": ("db.example.test/x?sslmode=%72equire", {}, TLS),
    "gssencmode_prefer": ("db.example.test/x?sslmode=verify-full&gssencmode=prefer", {}, GSS),
    "gssencmode_require": ("db.example.test/x?sslmode=verify-full&gssencmode=require", {}, GSS),
    "PGGSSENCMODE": ("db.example.test/x?sslmode=verify-full", {"PGGSSENCMODE": "prefer"}, GSS),
}
VERIFIED = {  # accepted because of verify-full; connects without GSS encryption
    "url": ("db.example.test/x?sslmode=verify-full", {}),
    "PGSSLMODE": ("db.example.test/x", {"PGSSLMODE": "verify-full"}),
    "percent_encoded": ("db.example.test/x?sslmode=verify%2Dfull", {}),
    "localhost": ("localhost/x?sslmode=verify-full", {}),
    "one_of_two_is_remote": ("/x?host=127.0.0.1,db.example.test&sslmode=verify-full", {}),
    "gssencmode_disable": ("db.example.test/x?sslmode=verify-full&gssencmode=disable", {}),
    "the_url_wins_over_PGGSSENCMODE": ("db.example.test/x?sslmode=verify-full&gssencmode=disable",
                                       {"PGGSSENCMODE": "require"}),
}
THIS_MACHINE = {  # accepted without TLS, and connected to as written
    "ipv4": ("127.0.0.1/x", {}),
    "ipv4_other": ("127.8.8.8/x?sslmode=disable", {}),
    "ipv6": ("[::1]/x", {}),
    "socket": ("/x?host=/var/run/postgresql", {}),
    "percent_encoded_socket": ("%2Fvar%2Frun%2Fpostgresql/x", {}),
    "default_socket": ("/x", {}),
    "PGHOST": ("/x", {"PGHOST": "127.0.0.1"}),
    "localhost_with_hostaddr": ("localhost/x?hostaddr=127.0.0.1", {}),
    "name_with_PGHOSTADDR": ("db.example.test/x", {"PGHOSTADDR": "::1"}),
    "hostaddr_alone": ("/x?hostaddr=127.0.0.1,::1", {}),
    "all_of_several": ("/x?host=127.0.0.1,/tmp,db.test&hostaddr=,,::1", {}),
}


def table(cases):
    return pytest.mark.parametrize("rest,variables", [value[:2] for value in cases.values()], ids=list(cases))


@pytest.fixture
def env(monkeypatch):
    """A complete configuration without a database and without any libpq variable; ``CARVIS_ENV`` is unset."""
    for name in (*LIBPQ, "CARVIS_ENV", "RENDER", DATABASE_URL_ENV, MIGRATION_DATABASE_URL_ENV, LOADER_DATABASE_URL_ENV,
                 OPERATOR_DATABASE_URL_ENV, "SPACETIMEDB_URI", "SPACETIMEDB_TOKEN", "SPACETIMEDB_DB_NAME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {"VAPI_WEBHOOK_SECRET": "s", "CARVIS_DEFAULT_SHOP_ID": "shop",
                        "CARVIS_QDRANT_COLLECTION": "carvis_specs_v2"}.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def configure(env, rest: str, variables: dict) -> None:
    for name in (DATABASE_URL_ENV, MIGRATION_DATABASE_URL_ENV, LOADER_DATABASE_URL_ENV, OPERATOR_DATABASE_URL_ENV):
        env.setenv(name, URL + rest)
    for name, value in variables.items():
        env.setenv(name, value)


def names_the_rule_only(message: str, setting: str, parameter: str) -> bool:
    return (message.startswith(f"{setting}: {parameter} ")
            and not any(value in message for value in (SECRET, "user", "example", "192.0.2", "127.0.0.1", "/tmp")))


# --- The rule -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("rest,variables,parameter", REFUSED.values(), ids=list(REFUSED))
def test_a_connection_without_verified_tls_is_refused(env, rest, variables, parameter, environment):
    configure(env, rest, variables)
    for setting in (DATABASE_URL_ENV, MIGRATION_DATABASE_URL_ENV):
        with pytest.raises(DatabaseConfigurationError) as caught:
            load_database_url(setting, environment)
        assert names_the_rule_only(str(caught.value), setting, parameter), caught.value


@table(VERIFIED)
def test_verified_tls_is_accepted_and_turns_gss_encryption_off(env, rest, variables):
    configure(env, rest, variables)
    status, url = load_database_url(DATABASE_URL_ENV, "staging")
    written = make_url(URL + rest)
    assert status == "configured"
    assert make_url(url.reveal()) == written.set(drivername="postgresql+psycopg").update_query_dict(
        {"gssencmode": "disable"})


@table(THIS_MACHINE)
def test_this_machine_needs_no_tls(env, rest, variables):
    configure(env, rest, variables)
    status, url = load_database_url(DATABASE_URL_ENV, "production")
    assert status == "configured"
    assert make_url(url.reveal()) == make_url(URL + rest).set(drivername="postgresql+psycopg")


@table(REFUSED)
def test_local_changes_nothing(env, rest, variables):
    configure(env, rest, variables)
    status, url = load_database_url(DATABASE_URL_ENV, "local")
    assert status == "configured"
    assert make_url(url.reveal()) == make_url(URL + rest).set(drivername="postgresql+psycopg")


# --- Everything that connects applies it ------------------------------------------------------------------------------

class Connected(Exception):
    """A connection was attempted."""


@pytest.fixture
def no_connection(monkeypatch):
    """``localhost`` leads to another machine here, and nothing may look it up or connect."""
    def attempt(*args, **kwargs):
        raise Connected()

    monkeypatch.setattr(socket, "getaddrinfo", attempt)
    monkeypatch.setattr(psycopg, "connect", attempt)
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", attempt)


def load_evidence() -> str:
    """What ``brain.entries load`` and ``workspace`` do first."""
    try:
        with entries._loading(entries.new_id()):
            return ""
    except entries.UsageError as error:
        return str(error)


def operator_command() -> str:
    """What every ``brain.updates`` command that reads or writes the database does first."""
    try:
        with updates._database():
            return ""
    except entries.UsageError as error:
        return str(error)


def start_api() -> str:
    try:
        load_settings()
    except DatabaseConfigurationError as error:
        return str(error)
    return ""


@pytest.mark.parametrize("environment", [None, "staging", "production", "local"])
def test_the_api_and_the_commands(env, no_connection, capsys, environment):
    if environment:
        env.setenv("CARVIS_ENV", environment)
    configure(env, "localhost/x", {})
    if environment == "local":
        assert start_api() == ""
        with pytest.raises(Connected):
            runtime_login.run(["check", "login"])
        with pytest.raises(Connected):
            load_evidence()
        with pytest.raises(Connected):
            operator_command()
        assert retention.main() == 1 and "Connected" in capsys.readouterr().err
        return
    assert names_the_rule_only(load_evidence(), LOADER_DATABASE_URL_ENV, TLS)
    assert names_the_rule_only(operator_command(), OPERATOR_DATABASE_URL_ENV, TLS)
    assert names_the_rule_only(start_api(), DATABASE_URL_ENV, TLS)
    assert runtime_login.run(["grant", "login"]) == 2
    prefix, _, message = capsys.readouterr().err.partition("runtime login: ")
    assert prefix == "" and names_the_rule_only(message, MIGRATION_DATABASE_URL_ENV, TLS)
    assert retention.main() == 2
    assert names_the_rule_only(capsys.readouterr().err, DATABASE_URL_ENV, TLS)


def alembic_current() -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), "current"], cwd=BACKEND,
                          env={**os.environ, "PYTHON_DOTENV_DISABLED": "1"}, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("environment", [None, "staging", "local"])
def test_the_migrations(env, environment):
    """Port 1 of this machine: whoever gets as far as connecting is refused there."""
    if environment:
        env.setenv("CARVIS_ENV", environment)
    configure(env, "localhost:1/x", {})
    result = alembic_current()
    assert result.returncode != 0 and SECRET not in result.stderr
    last = result.stderr.strip().splitlines()[-1]
    if environment == "local":
        assert "sslmode" not in result.stderr and "OperationalError" in result.stderr
    else:
        name, _, message = last.partition(": ")
        assert name.endswith("DatabaseConfigurationError")
        assert names_the_rule_only(message, MIGRATION_DATABASE_URL_ENV, TLS)
        assert "OperationalError" not in result.stderr


def test_an_unknown_environment_stops_the_commands(env, no_connection, capsys):
    env.setenv("CARVIS_ENV", SECRET)
    configure(env, "127.0.0.1/x", {})
    assert runtime_login.run(["check", "login"]) == 2 and retention.main() == 2
    assert "CARVIS_ENV must be one of" in (refusal := load_evidence()) and SECRET not in refusal
    assert "CARVIS_ENV must be one of" in (refusal := operator_command()) and SECRET not in refusal
    errors = capsys.readouterr().err
    assert errors.count("CARVIS_ENV must be one of") == 2 and SECRET not in errors


@pytest.mark.parametrize("rest", ["%2Ftmp/x", "/x?host=db.example.test:1&host=/tmp"])
def test_the_driver_gets_the_string_that_was_checked(env, rest):
    """SQLAlchemy reads both URLs as a host name to look up; libpq, and so the check, as a Unix socket."""
    from db.engine import create_app_engine

    given = []
    env.setattr(psycopg, "connect", lambda conninfo, **options: given.append((conninfo, options)) or 1 / 0)
    configure(env, rest, {})
    engine = create_app_engine(load_database_url(DATABASE_URL_ENV, "staging")[1])
    with pytest.raises(ZeroDivisionError):
        engine.connect()
    (conninfo, options), = given
    assert conninfo_to_dict(conninfo)["host"] == "/tmp"
    assert options == {"connect_timeout": 2, "prepare_threshold": None}


@pytest.mark.parametrize("command", [load_evidence, operator_command])
@pytest.mark.parametrize("rest", ["%2Ftmp/x", "/x?host=db.example.test:1&host=/tmp"])
def test_the_commands_give_the_driver_the_string_that_was_checked(env, rest, command):
    given = []
    env.setattr(psycopg, "connect", lambda conninfo, **options: given.append(conninfo) or 1 / 0)
    env.setenv("CARVIS_ENV", "staging")
    configure(env, rest, {})
    with pytest.raises(ZeroDivisionError):
        command()
    conninfo, = given
    assert conninfo_to_dict(conninfo)["host"] == "/tmp"


# --- A real server with a certificate from a private CA ---------------------------------------------------------------

def _certificate(name: str, issuer=None):
    """``(certificate, key)``: a CA when ``issuer`` is None, else a server certificate for ``name`` signed by it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    ca, ca_key = issuer or (None, key)
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(ca.subject if ca else subject)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
               .add_extension(x509.BasicConstraints(ca=ca is None, path_length=None), critical=True))
    if ca:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    return builder.sign(ca_key, hashes.SHA256()), key


def _pem(certificate) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding

    return certificate.public_bytes(Encoding.PEM).decode()


@pytest.mark.parametrize("environment", ["local", "production"])
def test_a_value_reaches_libpq_as_it_was_written(env, environment):
    """A space, a plus sign and a percent sign: in the options, the root certificate's path and the password."""
    env.setenv(DATABASE_URL_ENV, "postgresql://user:p+a%20b%3F%2B@db.example.test/x?sslmode=verify-full"
                                 "&sslrootcert=/tmp/my%20certs/ca%2B1.crt&options=-c%20lock_timeout%3D5s+-c%20jit%3Doff")
    _, url = load_database_url(DATABASE_URL_ENV, environment)
    params = conninfo_to_dict(libpq_conninfo(url))
    assert (params["password"], params["sslrootcert"], params["options"]) == (
        "p+a b?+", "/tmp/my certs/ca+1.crt", "-c lock_timeout=5s -c jit=off")


@pytest.fixture(scope="module")
def tls_server(admin_url, tmp_path_factory):  # noqa: F811
    """The test server with TLS on and a certificate for ``localhost``. Yields the two root files, right and wrong."""
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    ca = _certificate("CARVIS test CA")
    certificate, key = _certificate("localhost", ca)
    files = {"carvis_test.crt": _pem(certificate), "carvis_test.key": key.private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()}
    roots = tmp_path_factory.mktemp("roots")
    for name, root in (("right.crt", ca[0]), ("wrong.crt", _certificate("Another CA")[0])):
        (roots / name).write_text(_pem(root))

    def run(*statements):
        with psycopg.connect(admin_url, autocommit=True) as connection:
            for statement in statements:
                connection.execute(statement)

    def wait_for(state: str):
        run("SELECT pg_reload_conf()")
        for _ in range(100):  # each new connection sees the configuration that the server has loaded by then
            with psycopg.connect(admin_url, sslmode="prefer") as connection:
                if connection.execute("SELECT ssl::text FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone() == (state,):
                    return
            time.sleep(0.1)
        pytest.fail(f"the server did not turn TLS to {state}")

    settings = {"ssl": "on", "ssl_cert_file": "carvis_test.crt", "ssl_key_file": "carvis_test.key"}
    try:
        # The server's working directory is its data directory, where it also looks for both files.
        run(*(psycopg.sql.SQL("COPY (SELECT unnest(string_to_array({}, E'\\n'))) TO PROGRAM {}").format(
                  content.strip(), f"umask 077; cat > {name}") for name, content in files.items()),
            *(f"ALTER SYSTEM SET {name} = '{value}'" for name, value in settings.items()))
        wait_for("true")
        yield roots / "right.crt", roots / "wrong.crt"
    finally:
        run(*(f"ALTER SYSTEM RESET {name}" for name in settings))
        wait_for("false")
        run("COPY (SELECT) TO PROGRAM 'rm -f carvis_test.crt carvis_test.key'")


def through_the_api_engine(name: str) -> bool:
    from db.engine import create_app_engine

    engine = create_app_engine(load_database_url(name, "staging")[1])
    try:
        with engine.connect() as connection:
            return connection.execute(text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")).scalar()
    finally:
        engine.dispose()


def through_the_request_engine(name: str) -> bool:
    """The asynchronous connection that ``/v1``, ``/readyz`` and the retention purge share."""
    from db.engine import create_async_app_engine

    async def query():
        engine, resolver = create_async_app_engine(load_database_url(name, "staging")[1])
        try:
            async with engine.connect() as connection:
                return (await connection.execute(text(
                    "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()"))).scalar()
        finally:
            await engine.dispose()
            resolver.shutdown()

    return asyncio.run(query())


def tls_url(admin: str, root, host: str = "localhost", pinned: bool = False) -> str:
    """``localhost`` is a name, so the rule applies to it as to a remote server. A refusal is tested with the address
    ``pinned``: a name can have two, and the error is that of the last one."""
    query = {"host": host, "sslmode": "verify-full", "sslrootcert": str(root)}
    if pinned:
        query["hostaddr"] = make_url(admin).host
    return make_url(admin).update_query_dict(query).render_as_string(hide_password=False)


@pytest.mark.parametrize("connect", [through_the_api_engine, through_the_request_engine])
def test_a_server_is_accepted_only_with_the_right_root_and_name(env, admin_url, tls_server, connect):  # noqa: F811
    right, wrong = tls_server
    env.setenv(DATABASE_URL_ENV, tls_url(admin_url, right))
    assert connect(DATABASE_URL_ENV) is True
    env.setenv(DATABASE_URL_ENV, tls_url(admin_url, wrong, pinned=True))
    with pytest.raises(Exception, match="certificate verify failed"):
        connect(DATABASE_URL_ENV)
    env.setenv(DATABASE_URL_ENV, tls_url(admin_url, right, host="other.test", pinned=True))
    with pytest.raises(Exception, match='does not match host name "other.test"'):
        connect(DATABASE_URL_ENV)
    env.setenv(DATABASE_URL_ENV, tls_url(admin_url, "/nowhere/root.crt", pinned=True))
    with pytest.raises(Exception, match="root certificate file .* does not exist"):
        connect(DATABASE_URL_ENV)


def test_the_migrations_and_the_commands_verify_too(env, scratch, tls_server, capsys):  # noqa: F811
    right, wrong = tls_server
    env.setenv("CARVIS_ENV", "staging")
    env.setenv(MIGRATION_DATABASE_URL_ENV, tls_url(scratch.db_admin, right))
    assert runtime_login.run(["check", "nobody"]) == 1 and "missing" in capsys.readouterr().err  # it connected
    assert alembic_current().returncode == 0
    env.setenv(MIGRATION_DATABASE_URL_ENV, tls_url(scratch.db_admin, wrong, pinned=True))
    assert runtime_login.run(["check", "nobody"]) == 2 and "Could not connect" in capsys.readouterr().err
    assert "certificate verify failed" in alembic_current().stderr
    env.setenv(LOADER_DATABASE_URL_ENV, tls_url(scratch.db_admin, right))
    with pytest.raises(entries.Refused, match="database: 22023"):  # it connected; without migrations the role is missing
        load_evidence()
    env.setenv(LOADER_DATABASE_URL_ENV, tls_url(scratch.db_admin, wrong, pinned=True))
    assert "Could not connect" in load_evidence()
    env.setenv(OPERATOR_DATABASE_URL_ENV, tls_url(scratch.db_admin, right))
    assert operator_command() == ""  # it connected
    env.setenv(OPERATOR_DATABASE_URL_ENV, tls_url(scratch.db_admin, wrong, pinned=True))
    assert "Could not connect" in operator_command()
