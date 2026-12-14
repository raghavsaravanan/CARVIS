"""Connection rules shared by settings and readiness (M2 B2a; B1 deferred N2 and N3; TLS from M2 B10).

CARVIS connections must be fully described by the configured URL plus libpq's host/port variables:

- **Service files are refused (N3).** A ``service``/``servicefile`` parameter or a ``PGSERVICE`` /
  ``PGSERVICEFILE`` variable would let libpq read hosts, ports and options from a file that the
  bounded resolver never sees, so libpq would resolve names itself, outside the probe's deadline.
- **Host, address and port counts follow libpq's rule (N2).** The effective hosts come from the
  ``host`` parameter, else ``PGHOST``; addresses from ``hostaddr``, else ``PGHOSTADDR``; ports from
  ``port``, else ``PGPORT``. When both hosts and addresses are given their counts must match, and the
  number of connection targets is that count (or the address count alone); libpq accepts one port for
  every target or exactly one port per target and rejects anything else. CARVIS rejects the same
  configurations instead of silently using the first port, and accepts every combination libpq does.
- **Outside local, TLS is verified (B10).** The effective ``sslmode`` must be ``verify-full``, and GSS encryption,
  which libpq would prefer to TLS and which checks no certificate, is off. The one exception: every target is this
  machine, that is, a Unix socket or a numeric loopback address. A host name counts only through its own
  ``hostaddr``: a resolver decides where a name leads, ``localhost`` included. libpq itself refuses ``verify-full``
  without a root certificate. :func:`settings.load_database_url` applies this rule.

Errors name the rule only, never a value.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Mapping

# libpq reads each of these connection parameters from its environment variable when the parameter
# is absent. Every CARVIS code path that interprets one of them must do the same (B2a round 3).
LIBPQ_ENVIRONMENT = {"host": "PGHOST", "hostaddr": "PGHOSTADDR", "port": "PGPORT",
                     "load_balance_hosts": "PGLOADBALANCEHOSTS", "sslmode": "PGSSLMODE",
                     "gssencmode": "PGGSSENCMODE"}

SERVICE_PARAMETERS = ("service", "servicefile")
SERVICE_VARIABLES = ("PGSERVICE", "PGSERVICEFILE")
DEFAULT_PORT = "5432"


def libpq_string(url) -> str:
    """A SQLAlchemy URL as libpq reads it. SQLAlchemy leaves a space in the password and writes one in a query value as
    ``+`` (and a real plus sign there as ``%2B``); libpq refuses the first and takes the second literally."""
    base, mark, query = url.set(drivername="postgresql").render_as_string(hide_password=False).partition("?")
    return base.replace(" ", "%20") + mark + query.replace("+", "%20")


class ConnectionConfigError(ValueError):
    """The connection settings are not explicit enough for CARVIS. Names the rule, never values."""


def libpq_setting(params: Mapping[str, object], name: str, environ: Mapping[str, str] | None = None) -> str:
    """The effective value of a libpq parameter: the parameter, else its environment variable."""
    environ = os.environ if environ is None else environ
    return str(params.get(name) or environ.get(LIBPQ_ENVIRONMENT[name]) or "")


def reject_service_files(params: Mapping[str, object], environ: Mapping[str, str] | None = None) -> None:
    environ = os.environ if environ is None else environ
    if any(params.get(name) for name in SERVICE_PARAMETERS):  # a blank is a service name to libpq
        raise ConnectionConfigError("libpq service files are not supported; configure hosts in the URL.")
    if any(environ.get(name) for name in SERVICE_VARIABLES):
        raise ConnectionConfigError("PGSERVICE and PGSERVICEFILE are not supported; configure hosts in the URL.")


def host_port_entries(params: Mapping[str, object], environ: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """``(host, port)`` per effective host, in configured order, applying libpq's count rule.

    An empty host means libpq's default (a Unix socket); an empty port means the default port.
    """
    hosts_value = libpq_setting(params, "host", environ)
    addresses_value = libpq_setting(params, "hostaddr", environ)
    ports_value = libpq_setting(params, "port", environ)
    hosts = hosts_value.split(",")
    if addresses_value:
        addresses = addresses_value.split(",")
        if hosts_value and len(addresses) != len(hosts):
            raise ConnectionConfigError("The number of host addresses must match the number of hosts.")
        if not hosts_value:
            hosts = [""] * len(addresses)  # one target per address; libpq needs no host name then
    ports = ports_value.split(",")
    if len(ports) != 1 and len(ports) != len(hosts):
        raise ConnectionConfigError("The number of ports must be one or match the number of hosts.")
    return [(host, (ports[index] if len(ports) > 1 else ports[0]) or DEFAULT_PORT)
            for index, host in enumerate(hosts)]


def _parse(conninfo: str) -> dict[str, object]:
    from psycopg.conninfo import conninfo_to_dict

    try:
        return conninfo_to_dict(conninfo)
    except Exception:  # noqa: BLE001 - a parse error can quote the string; its text is discarded
        raise ConnectionConfigError("The connection string cannot be parsed.") from None


def validate_conninfo(conninfo: str, environ: Mapping[str, str] | None = None) -> None:
    """Apply the first two rules to a libpq connection string. Never echoes the string."""
    params = _parse(conninfo)
    reject_service_files(params, environ)
    host_port_entries(params, environ)


def _is_this_machine(target: str) -> bool:
    if not target or target.startswith("/"):
        return True  # a Unix socket (libpq's default when there is no host)
    try:
        return ipaddress.ip_address(target).is_loopback
    except ValueError:
        return False  # a name


def verified_tls_parameters(conninfo: str, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Refuse a connection that breaks the TLS rule; return the parameters to connect with in addition."""
    params = _parse(conninfo)
    hosts = [host for host, _ in host_port_entries(params, environ)]
    # As in libpq, an entry's address, when it has one, is where the connection goes, whatever its host says.
    value = libpq_setting(params, "hostaddr", environ)
    addresses = value.split(",") if value else [""] * len(hosts)
    if all(_is_this_machine(address or host) for host, address in zip(hosts, addresses, strict=True)):
        return {}
    if libpq_setting(params, "sslmode", environ) != "verify-full":
        raise ConnectionConfigError(
            "sslmode (or PGSSLMODE) must be verify-full outside local, unless every target is a Unix socket or a "
            "numeric loopback address.")
    if libpq_setting(params, "gssencmode", environ) not in ("", "disable"):
        raise ConnectionConfigError("gssencmode (or PGGSSENCMODE) must be unset or disable where TLS is required.")
    return {"gssencmode": "disable"}
