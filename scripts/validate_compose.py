"""Static validation of docker-compose.yml + Caddyfile (host has no docker).

Checks: required services exist; postgres/redis publish NO host ports;
app exposes 8000; frontend exists, is built from ./frontend, exposes 3000
with NO host port; caddy publishes 80/443 and depends on both upstreams;
the Caddyfile proxies to app:8000; the wenyro.com production block routes
/api/*, /tg-webhook and /ws/* to app:8000 and everything else to
frontend:3000 (the :80 dev block stays); the frontend Dockerfile exposes
3000 and runs `node build`.
"""

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    if cond:
        print(f"PASS: {msg}")
    else:
        failures.append(msg)
        print(f"FAIL: {msg}")


def published_ports(service: dict) -> list[str]:
    ports = service.get("ports") or []
    return [
        p if isinstance(p, str) else f"{p.get('published', '')}:{p.get('target', '')}"
        for p in ports
    ]


def exposed_ports(service: dict) -> list[str]:
    expose = service.get("expose") or []
    return [str(e) for e in expose]


def main() -> int:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services = compose.get("services", {})

    for svc in ("app", "caddy", "frontend", "postgres", "redis"):
        check(svc in services, f"service '{svc}' exists")

    check(not published_ports(services["postgres"]), "postgres has no host port mappings")
    check(not published_ports(services["redis"]), "redis has no host port mappings")

    check("8000:8000" in published_ports(services["app"]), "app publishes 8000:8000")
    caddy_ports = published_ports(services["caddy"])
    check("80:80" in caddy_ports and "443:443" in caddy_ports, "caddy publishes 80 and 443")

    check("build" in services["app"], "app is built from ./backend")

    # Stage 15: the frontend service — internal-only container.
    frontend = services["frontend"]
    check(frontend.get("build") == "./frontend", "frontend is built from ./frontend")
    check(not published_ports(frontend), "frontend has no host port mappings")
    check("3000" in exposed_ports(frontend), "frontend exposes 3000 internally")
    caddy_depends = services["caddy"].get("depends_on") or []
    if isinstance(caddy_depends, dict):
        caddy_depends = list(caddy_depends.keys())
    check(
        "app" in caddy_depends and "frontend" in caddy_depends,
        "caddy depends on app and frontend",
    )

    caddyfile = (ROOT / "Caddyfile").read_text()
    check(
        bool(re.search(r"reverse_proxy\s+app:8000", caddyfile)),
        "Caddyfile reverse-proxies to app:8000",
    )

    # Dev block (:80) must survive the production block addition.
    check(
        bool(re.search(r"^:80\s*\{", caddyfile, re.MULTILINE)),
        "Caddyfile keeps the :80 local-dev block",
    )

    # Production block: wenyro.com routes /api/*, /tg-webhook and /ws/* to the
    # backend (compose service 'app') and everything else to the frontend.
    prod_match = re.search(r"^wenyro\.com\s*\{(.*)$", caddyfile, re.MULTILINE | re.DOTALL)
    check(prod_match is not None, "Caddyfile has a wenyro.com production block")
    if prod_match:
        prod_block = prod_match.group(1)

        def handle_upstream(path: str) -> str | None:
            m = re.search(
                r"handle\s+" + re.escape(path) + r"\s*\{[^}]*?reverse_proxy\s+(\S+)",
                prod_block,
            )
            return m.group(1) if m else None

        for path in ("/api/*", "/tg-webhook", "/ws/*"):
            check(
                handle_upstream(path) == "app:8000",
                f"Caddyfile prod block routes {path} to app:8000",
            )
        default_m = re.search(r"handle\s*\{[^}]*?reverse_proxy\s+(\S+)", prod_block)
        check(
            default_m is not None and default_m.group(1) == "frontend:3000",
            "Caddyfile prod block routes everything else to frontend:3000",
        )
        check(
            "encode zstd gzip" in prod_block,
            "Caddyfile prod block enables zstd/gzip encoding",
        )

    dockerfile = (ROOT / "backend" / "Dockerfile").read_text()
    check("EXPOSE 8000" in dockerfile, "Dockerfile exposes 8000")
    check("uvicorn" in dockerfile, "Dockerfile runs uvicorn")

    frontend_dockerfile = (ROOT / "frontend" / "Dockerfile").read_text()
    check("EXPOSE 3000" in frontend_dockerfile, "frontend Dockerfile exposes 3000")
    check("node build" in frontend_dockerfile, "frontend Dockerfile runs node build")

    print(f"\n{'OK' if not failures else 'FAILED'}: {len(failures)} failure(s)")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
