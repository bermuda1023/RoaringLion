"""The shipped deploy templates never put an open API on a network, and the UI nginx never forwards a caller's identity.

These tests read the templates as text / JSON / YAML. Two of them also run the real tool when it is
installed (set KRAKEN_TEST_NGINX_BIN / KRAKEN_TEST_HELM_BIN, or have `nginx` / `helm` on PATH); they are
skipped otherwise. Nothing here talks to the network beyond 127.0.0.1.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

try:  # PyYAML is not a declared dependency; the text checks below do not need it.
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

REPO = Path(__file__).resolve().parents[2]
needs_yaml = pytest.mark.skipif(yaml is None, reason="PyYAML is not installed")

UI_NGINX_CONFS = ["frontend/nginx.conf", "frontend/nginx.appliance.conf"]
SSO_NGINX_EXAMPLE = "deploy/customer-bundle/nginx.sso-auth-request.conf.example"

# Headers a caller could use to claim to be someone, or to claim to be the trusted gateway.
MUST_STRIP = [
    "X-Kraken-Proxy-Secret",
    "X-Auth-Request-User",
    "X-Auth-Request-Email",
    "X-Forwarded-User",
    "X-Forwarded-Email",
    "X-Remote-User",
    "Remote-User",
]
# Headers real callers need and that must still reach the API.
MUST_PASS = ["X-Kraken-Actor-Name", "Authorization", "X-API-Key"]

DEV_FLAG = "KRAKEN_DEV_NO_AUTH"


def _read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- nginx: static checks


def _strip_comments(conf: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in conf.splitlines())


def _blocks(conf: str, keyword: str) -> list[tuple[str, str]]:
    """(header, body) for every `keyword ... { ... }` block, by brace matching."""
    text = _strip_comments(conf)
    found = []
    for m in re.finditer(rf"(?m)^\s*{keyword}\b([^{{;]*)\{{", text):
        depth, i = 1, m.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        found.append((m.group(1).strip(), text[m.end() : i - 1]))
    return found


def _server_level(conf: str) -> str:
    """The server block with its nested location blocks removed."""
    (_, body), = _blocks(conf, "server")
    out, depth = [], 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _set_headers(block: str) -> dict[str, str]:
    return {
        name.lower(): value.strip()
        for name, value in re.findall(r"proxy_set_header\s+(\S+)\s+([^;]*);", block)
    }


def _csp(conf: str) -> dict[str, list[str]]:
    policies = re.findall(r'add_header\s+Content-Security-Policy\s+"([^"]+)"\s+always;', conf)
    assert len(policies) == 1, "expected exactly one Content-Security-Policy header"
    out = {}
    for part in policies[0].split(";"):
        words = part.split()
        if words:
            out[words[0]] = words[1:]
    return out


@pytest.mark.parametrize("rel", UI_NGINX_CONFS)
def test_ui_nginx_clears_caller_identity_headers_on_every_proxied_route(rel: str):
    conf = _read(rel)
    server_headers = _set_headers(_server_level(conf))

    for name in MUST_STRIP:
        assert server_headers.get(name.lower()) == '""', f"{rel} must clear {name} before proxying"
    for name in MUST_PASS:
        assert name.lower() not in server_headers, f"{rel} must leave {name} alone"
    # The normal proxy headers are still sent.
    assert server_headers.get("host") == "$host"
    assert "x-forwarded-for" in server_headers

    proxied = [(head, body) for head, body in _blocks(conf, "location") if "proxy_pass" in body]
    assert len(proxied) >= 2, "expected the /api/ and docs proxy locations"
    for head, body in proxied:
        # A location that sets any proxy_set_header loses every inherited one, including the clears.
        assert "proxy_set_header" not in body, f"{rel}: location {head} must not set its own proxy headers"

    # The UI nginx is not the SSO gateway: it never names a user or sends the secret itself.
    assert "auth_request" not in _strip_comments(conf)


@pytest.mark.parametrize("rel", UI_NGINX_CONFS + [SSO_NGINX_EXAMPLE])
def test_static_ui_gets_security_headers_and_a_script_safe_csp(rel: str):
    conf = _read(rel)
    (_, ui_block), = [(h, b) for h, b in _blocks(conf, "location") if h == "/"]
    for header in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy", "Content-Security-Policy"):
        assert re.search(rf"add_header\s+{header}\s+.*\balways;", ui_block), f"{rel}: {header} missing on the UI"

    csp = _csp(conf)
    # Attack side: no inline or eval script anywhere, no framing, no plugins, no <base> hijack.
    assert csp["script-src"] == ["'self'"]
    for directive, sources in csp.items():
        if directive.startswith("script-src") or directive in {"default-src", "worker-src"}:
            assert "'unsafe-inline'" not in sources and "'unsafe-eval'" not in sources, directive
            assert "*" not in sources and "data:" not in sources and "blob:" not in sources, directive
    assert csp["default-src"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]

    # Legitimate side: what the UI really loads is allowed.
    index_html = _read("frontend/index.html")
    for host in re.findall(r'<link[^>]+href="(https://[^/"]+)[^"]*"[^>]+rel="stylesheet"', index_html, flags=re.S):
        assert host in csp["style-src"], f"stylesheet host {host} from index.html is not allowed"
    assert "'self'" in csp["connect-src"] and "https://api.mapbox.com" in csp["connect-src"]
    assert "https://fonts.gstatic.com" in csp["font-src"]
    assert "data:" in csp["img-src"] and "blob:" in csp["img-src"]
    assert csp["media-src"] == ["'self'"]


def test_sso_nginx_example_takes_the_user_only_from_the_sso_answer():
    conf = _read(SSO_NGINX_EXAMPLE)
    locations = dict(_blocks(conf, "location"))
    api = locations["/api/"]
    headers = _set_headers(api)

    assert "auth_request /oauth2/auth;" in api
    assert re.search(r"auth_request_set\s+\$kraken_sso_user\s+\$upstream_http_x_auth_request_user;", api)
    # The identity is the verified one, never a request header ($http_*) the caller controls.
    assert headers["x-auth-request-user"] == "$kraken_sso_user"
    assert "$http_" not in api
    assert headers["x-kraken-proxy-secret"].startswith('"CHANGE_ME'), "the example must not ship a usable secret"
    for name in MUST_STRIP:
        if name.lower() in {"x-auth-request-user", "x-kraken-proxy-secret"}:
            continue
        assert headers.get(name.lower()) == '""', f"/api/ must clear {name}"

    # Routes without the SSO check fall back to the server-level clears.
    server_headers = _set_headers(_server_level(conf))
    for name in MUST_STRIP:
        assert server_headers.get(name.lower()) == '""'
    for path in ("= /api/health", "= /api/system/deployment-status"):
        assert "proxy_set_header" not in locations[path] and "auth_request" not in locations[path]
    assert "internal;" in locations["= /oauth2/auth"]


# --------------------------------------------------------------------------- nginx: real run


def _nginx_bin() -> str | None:
    return os.environ.get("KRAKEN_TEST_NGINX_BIN") or shutil.which("nginx")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Upstream(http.server.BaseHTTPRequestHandler):
    """Stands in for the API (echoes the headers it got) and for the SSO service (/oauth2/auth)."""

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/oauth2/auth"):
            if "sso=alice" in (self.headers.get("Cookie") or ""):
                self.send_response(202)
                self.send_header("X-Auth-Request-User", "alice@corp.example")
            else:
                self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps({k.lower(): v for k, v in self.headers.items()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def run_nginx(tmp_path):
    """Start the real nginx with one of the repo configs, wired to a local stand-in upstream."""
    binary = _nginx_bin()
    if not binary:
        pytest.skip("nginx is not installed")
    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    up = f"http://127.0.0.1:{upstream.server_address[1]}"
    procs = []

    def start(rel: str) -> str:
        port = _free_port()
        site = _read(rel)
        site = site.replace("http://api:8000", up).replace("http://oauth2-proxy:4180", up)
        site = re.sub(r"listen\s+\d+;", f"listen 127.0.0.1:{port};", site)
        site = site.replace("root /usr/share/nginx/html;", f"root {tmp_path / 'html'};")
        (tmp_path / "html").mkdir(exist_ok=True)
        (tmp_path / "html" / "index.html").write_text("<html>ui</html>")
        (tmp_path / "site.conf").write_text(site)
        temp = " ".join(
            f"{d}_temp_path {tmp_path / d};" for d in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi")
        )
        user = "user root;" if hasattr(os, "geteuid") and os.geteuid() == 0 else ""
        (tmp_path / "nginx.conf").write_text(
            f"daemon off; {user} pid {tmp_path / 'nginx.pid'}; error_log {tmp_path / 'error.log'} warn;\n"
            f"events {{}}\nhttp {{ access_log off; types {{ text/html html; }} {temp}\n"
            f"include {tmp_path / 'site.conf'}; }}\n"
        )
        proc = subprocess.Popen(
            [binary, "-c", str(tmp_path / "nginx.conf")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        procs.append(proc)
        deadline = time.time() + 10
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"nginx refused {rel}: {proc.stderr.read().decode()[-500:]}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                return f"http://127.0.0.1:{port}"
            except OSError:
                time.sleep(0.05)
        pytest.fail("nginx did not start")

    yield start
    for proc in procs:
        proc.terminate()
        proc.wait(timeout=10)
    upstream.shutdown()


def _get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], dict[str, str]]:
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read()
            seen = json.loads(raw) if resp.headers.get("Content-Type") == "application/json" else {}
            return resp.status, seen, {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, {}, {k.lower(): v for k, v in exc.headers.items()}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


FORGED = {
    "X-Auth-Request-User": "ceo@corp.example",
    "X-Auth-Request-Email": "ceo@corp.example",
    "X-Forwarded-User": "ceo",
    "X-Forwarded-Email": "ceo@corp.example",
    "X-Remote-User": "ceo",
    "Remote-User": "ceo",
    "X-Kraken-Proxy-Secret": "a-guess-or-a-leaked-secret",
    "True-Client-IP": "9.9.9.9",
    "CF-Connecting-IP": "9.9.9.9",
}
LEGIT = {"X-Kraken-Actor-Name": "Jane Doe", "Authorization": "Bearer krk_live_abc", "X-API-Key": "krk_live_abc"}


@pytest.mark.parametrize("rel", UI_NGINX_CONFS)
def test_real_nginx_drops_forged_identity_and_keeps_real_headers(run_nginx, rel: str):
    base = run_nginx(rel)

    for path in ("/api/contracts", "/openapi.json"):
        status, seen, _ = _get(base + path, {**FORGED, **LEGIT})
        assert status == 200
        for name in FORGED:
            assert name.lower() not in seen, f"{path}: nginx passed the caller's {name} to the API"
        for name, value in LEGIT.items():
            assert seen.get(name.lower()) == value, f"{path}: nginx lost {name}"
        assert seen.get("x-forwarded-for")

    # The static UI answers with the security headers, also on a deep link served by the SPA fallback.
    status, _, resp_headers = _get(base + "/portfolio/variance", {})
    assert status == 200
    assert "script-src 'self';" in resp_headers["content-security-policy"]
    assert resp_headers["x-content-type-options"] == "nosniff"
    assert resp_headers["x-frame-options"] == "DENY"
    assert "strict-transport-security" not in resp_headers
    _, _, https_headers = _get(base + "/", {"X-Forwarded-Proto": "https"})
    assert https_headers["strict-transport-security"].startswith("max-age=")


def test_real_nginx_sso_example_refuses_without_session_and_sends_only_the_verified_user(run_nginx):
    base = run_nginx(SSO_NGINX_EXAMPLE)

    # No SSO session: forged identity plus a secret gets nowhere.
    status, seen, _ = _get(base + "/api/contracts", dict(FORGED))
    assert status == 401 and seen == {}

    # Signed-in user who also forges someone else's identity: the API sees the verified user only.
    status, seen, _ = _get(base + "/api/contracts", {**FORGED, **LEGIT, "Cookie": "sso=alice"})
    assert status == 200
    assert seen["x-auth-request-user"] == "alice@corp.example"
    assert seen["x-kraken-proxy-secret"].startswith("CHANGE_ME")  # nginx's own value, not the caller's
    for name in ("X-Forwarded-User", "X-Auth-Request-Email", "X-Remote-User", "Remote-User", "True-Client-IP"):
        assert name.lower() not in seen
    assert seen["x-kraken-actor-name"] == "Jane Doe"

    # Health stays reachable without login and carries no identity.
    status, seen, _ = _get(base + "/api/health", dict(FORGED))
    assert status == 200
    assert not any(name.lower() in seen for name in FORGED)

    # The UI sends a visitor with no session to sign in, and serves a signed-in one.
    status, _, resp_headers = _get(base + "/portfolio", {})
    assert status == 302 and resp_headers["location"].endswith("/oauth2/start?rd=/portfolio")
    status, _, resp_headers = _get(base + "/portfolio", {"Cookie": "sso=alice"})
    assert status == 200 and "content-security-policy" in resp_headers
    # The SSO check endpoint is not callable from outside.
    assert _get(base + "/oauth2/auth", {"Cookie": "sso=alice"})[0] == 404


# --------------------------------------------------------------------------- Helm chart

HELM_DIR = "deploy/helm/roaringlion"
REQUIRED_API_ENV = {
    "KRAKEN_AUTH_MODE",
    "KRAKEN_AUTH_PROXY_SECRET",
    "CORS_ALLOW_ORIGINS",
    "KRAKEN_DISABLE_OPENAPI_DOCS",
    "KRAKEN_ENABLE_HSTS",
}


def test_helm_templates_wire_auth_tls_storage_and_no_secret_literals():
    template = _read(f"{HELM_DIR}/templates/platform.yaml")
    values = _read(f"{HELM_DIR}/values.yaml")

    for name in REQUIRED_API_ENV:
        assert f"- name: {name}\n" in template, f"API container is missing {name}"
    # The proxy secret comes from a Kubernetes Secret, never from values.
    secret_env = re.search(r"- name: KRAKEN_AUTH_PROXY_SECRET\n\s+valueFrom:\n\s+secretKeyRef:", template)
    assert secret_env, "KRAKEN_AUTH_PROXY_SECRET must be a secretKeyRef"
    assert not re.search(r"(?mi)^\s*[\w.]*(proxy_?secret|password|api_?keys_?json|license_?key)\w*\s*:\s*\S", values)
    assert re.search(r'- name: KRAKEN_DISABLE_OPENAPI_DOCS\n\s+value: "1"', template)
    assert re.search(r'- name: KRAKEN_ENABLE_HSTS\n\s+value: "1"', template)
    # No open mode, no floating tag, TLS on the ingress, a volume for the data dir.
    assert 'fail "api.authMode must be trusted_proxy or api_key' in template
    assert DEV_FLAG not in template + values and "KRAKEN_ALLOW_UNAUTHENTICATED_LAN" not in template + values
    assert ":latest" not in template + values
    assert "must not be latest" in _read(f"{HELM_DIR}/templates/_helpers.tpl")
    assert re.search(r"\n  tls:\n\s+- hosts:", template) and "ingress.tlsSecretName is required" in template
    assert "kind: PersistentVolumeClaim" in template and "mountPath: /data" in template
    assert template.count("securityContext:") == 4  # pod + container, for API and web


@needs_yaml
def test_helm_values_default_to_hardened_single_replica():
    values = yaml.safe_load(_read(f"{HELM_DIR}/values.yaml"))

    assert values["api"]["authMode"] == "trusted_proxy"
    assert values["api"]["replicas"] == 1
    assert values["api"]["image"]["tag"] == "" and values["web"]["image"]["tag"] == ""
    assert values["persistence"]["enabled"] is True
    assert values["ingress"]["tlsSecretName"] and values["ingress"]["allowPlainHttp"] is False
    for tier in ("api", "web"):
        pod = values[tier]["podSecurityContext"]
        ctr = values[tier]["containerSecurityContext"]
        assert pod["runAsNonRoot"] is True and pod["runAsUser"] > 0
        assert ctr["allowPrivilegeEscalation"] is False
        assert ctr["readOnlyRootFilesystem"] is True
        assert ctr["capabilities"]["drop"] == ["ALL"]
    # The UID matches what each image runs as.
    assert values["api"]["podSecurityContext"]["runAsUser"] == 10001
    assert "USER 10001:10001" in _read("Dockerfile.appliance")
    assert "ARG KRAKEN_IMAGE_USER=10001:10001" in _read("Dockerfile")
    assert values["web"]["podSecurityContext"]["runAsUser"] == 101
    assert "USER 101:101" in _read("frontend/Dockerfile.appliance")


def _helm_bin() -> str | None:
    return os.environ.get("KRAKEN_TEST_HELM_BIN") or shutil.which("helm")


def _helm_template(tmp_path: Path, *sets: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "HELM_CACHE_HOME": str(tmp_path / "cache"),
        "HELM_CONFIG_HOME": str(tmp_path / "config"),
        "HELM_DATA_HOME": str(tmp_path / "data"),
    }
    args = [_helm_bin(), "template", "kraken", str(REPO / HELM_DIR)]
    for item in sets:
        args += ["--set", item]
    return subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)


@needs_yaml
def test_helm_render_refuses_unsafe_installs_and_renders_a_closed_one(tmp_path):
    if not _helm_bin():
        pytest.skip("helm is not installed")
    tags = ("api.image.tag=2027.1", "web.image.tag=2027.1")

    # Refused: no tag, a floating tag, an open auth mode, an ingress without TLS.
    assert _helm_template(tmp_path).returncode != 0
    assert "must not be latest" in _helm_template(tmp_path, "api.image.tag=latest", tags[1]).stderr
    for mode in ("none", "", "open"):
        refused = _helm_template(tmp_path, *tags, f"api.authMode={mode}")
        assert refused.returncode != 0 and "api.authMode must be" in refused.stderr
    no_tls = _helm_template(tmp_path, *tags, "ingress.tlsSecretName=")
    assert no_tls.returncode != 0 and "tlsSecretName is required" in no_tls.stderr

    # The default install renders, with login, TLS, storage and locked-down pods.
    ok = _helm_template(tmp_path, *tags, "ingress.host=kraken.client.example")
    assert ok.returncode == 0, ok.stderr
    docs = [d for d in yaml.safe_load_all(ok.stdout) if d]
    by_kind = {(d["kind"], d["metadata"]["name"]): d for d in docs}

    api_dep = by_kind[("Deployment", "roaringlion-api")]
    assert api_dep["spec"]["replicas"] == 1
    pod = api_dep["spec"]["template"]["spec"]
    api = pod["containers"][0]
    assert api["image"] == "ghcr.io/anfossi-capital/kraken-appliance:2027.1"
    env = {e["name"]: e for e in api["env"]}
    assert env["KRAKEN_AUTH_MODE"]["value"] == "trusted_proxy"
    assert env["CORS_ALLOW_ORIGINS"]["value"] == "https://kraken.client.example"
    assert env["KRAKEN_DISABLE_OPENAPI_DOCS"]["value"] == "1"
    assert env["KRAKEN_ENABLE_HSTS"]["value"] == "1"
    assert "value" not in env["KRAKEN_AUTH_PROXY_SECRET"]
    assert env["KRAKEN_AUTH_PROXY_SECRET"]["valueFrom"]["secretKeyRef"]["key"] == "KRAKEN_AUTH_PROXY_SECRET"
    assert DEV_FLAG not in env and "KRAKEN_ALLOW_UNAUTHENTICATED_LAN" not in env
    assert pod["securityContext"]["runAsNonRoot"] is True and pod["securityContext"]["runAsUser"] == 10001
    assert api["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert {"name": "data", "mountPath": "/data"} in api["volumeMounts"]
    assert ("PersistentVolumeClaim", "roaringlion-data") in by_kind

    web = by_kind[("Deployment", "roaringlion-web")]["spec"]["template"]["spec"]
    assert web["securityContext"]["runAsNonRoot"] is True
    assert web["containers"][0]["securityContext"]["capabilities"]["drop"] == ["ALL"]

    ingress = by_kind[("Ingress", "roaringlion-ingress")]
    assert ingress["spec"]["tls"] == [{"hosts": ["kraken.client.example"], "secretName": "roaringlion-tls"}]

    # The other supported mode still renders.
    assert _helm_template(tmp_path, *tags, "api.authMode=api_key").returncode == 0


# --------------------------------------------------------------------------- ECS


def test_ecs_task_sets_auth_and_reads_the_proxy_secret_from_secrets_manager():
    task = json.loads(_read("deploy/ecs/task-definition.json"))
    api = next(c for c in task["containerDefinitions"] if c["name"] == "roaringlion-api")
    env = {e["name"]: e["value"] for e in api["environment"]}
    secrets = {s["name"]: s["valueFrom"] for s in api["secrets"]}

    assert env["KRAKEN_AUTH_MODE"] == "trusted_proxy"
    assert env["KRAKEN_DISABLE_OPENAPI_DOCS"] == "1"
    assert env["KRAKEN_ENABLE_HSTS"] == "1"
    assert env["CORS_ALLOW_ORIGINS"].startswith("https://") and "*" not in env["CORS_ALLOW_ORIGINS"]
    assert secrets["KRAKEN_AUTH_PROXY_SECRET"].startswith("arn:aws:secretsmanager:")
    assert "DATABASE_URL" in secrets  # unchanged
    # Never a literal secret, never the open flags, never a floating tag.
    assert "KRAKEN_AUTH_PROXY_SECRET" not in env
    assert DEV_FLAG not in env and "KRAKEN_ALLOW_UNAUTHENTICATED_LAN" not in env
    for container in task["containerDefinitions"]:
        assert not container["image"].endswith(":latest") and ":" in container["image"].rsplit("/", 1)[-1]


# --------------------------------------------------------------------------- developer / demo paths


@needs_yaml
def test_dev_compose_is_explicitly_open_and_local_only():
    compose = yaml.safe_load(_read("docker-compose.yml"))
    assert compose["services"]["api"]["environment"][DEV_FLAG] == "1"
    published = [p for svc in compose["services"].values() for p in svc.get("ports", [])]
    assert published, "expected the dev stack to publish the API and UI"
    for port in published:
        assert str(port).startswith("127.0.0.1:"), f"dev port {port} must be published on 127.0.0.1 only"


def test_dev_compose_text_fallback():
    text = _read("docker-compose.yml")
    assert re.search(rf'(?m)^\s+{DEV_FLAG}: "1"\s*$', text)
    ports = re.findall(r'(?m)^\s+- "([^"]*:\d+)"\s*$', text)
    assert ports and all(p.startswith("127.0.0.1:") for p in ports)


def test_render_demo_and_local_dev_say_out_loud_that_they_run_open():
    render = _read("render.yaml")
    assert re.search(rf'- key: {DEV_FLAG}\n\s+value: "1"', render)
    assert "must never hold client data" in render

    init = _read("init.sh")
    assert init.index(f"export {DEV_FLAG}=1") < init.index("uvicorn app.main:app")

    readme = _read("README.md")
    assert f"{DEV_FLAG}=1 PYTHONPATH=. uvicorn app.main:app" in readme
    assert "`503`" in readme


def test_customer_paths_never_carry_the_developer_flag():
    for rel in (
        "Dockerfile.appliance",
        "frontend/Dockerfile.appliance",
        "deploy/customer-bundle/docker-compose.onprem.yml",
        "deploy/customer-bundle/docker-compose.cloud.yml",
        "deploy/customer-bundle/.env.example",
        "deploy/customer-bundle/install.sh",
        "deploy/ecs/task-definition.json",
        f"{HELM_DIR}/values.yaml",
        f"{HELM_DIR}/templates/platform.yaml",
        "Dockerfile",
    ):
        assert DEV_FLAG not in _read(rel), f"{rel} must not set the developer no-login flag"


@pytest.mark.parametrize("rel", ["deploy/customer-bundle/docker-compose.onprem.yml", "deploy/customer-bundle/docker-compose.cloud.yml"])
def test_customer_bundle_still_defaults_to_sso_and_keeps_the_api_port_local(rel: str):
    text = _read(rel)
    assert "KRAKEN_AUTH_MODE: ${KRAKEN_AUTH_MODE:-trusted_proxy}" in text
    assert "KRAKEN_AUTH_PROXY_SECRET: ${KRAKEN_AUTH_PROXY_SECRET:-}" in text  # no built-in secret
    assert "KRAKEN_ALLOW_UNAUTHENTICATED_LAN: ${KRAKEN_ALLOW_UNAUTHENTICATED_LAN:-0}" in text
    # The gateway-facing API port is published on loopback unless the operator says otherwise.
    assert '- "${KRAKEN_API_BIND:-127.0.0.1}:${KRAKEN_API_PORT:-8000}:8000"' in text
    assert '- "${KRAKEN_HTTP_PORT:-8080}:8080"' in text  # the UI port is unchanged


# --------------------------------------------------------------------------- source image runs non-root


def test_source_dockerfile_runtime_stage_is_non_root_by_default():
    runtime = _read("Dockerfile").split("AS runtime", 1)[1]
    assert "useradd --uid 10001" in runtime
    assert "ARG KRAKEN_IMAGE_USER=10001:10001" in runtime
    assert runtime.index("USER ${KRAKEN_IMAGE_USER}") < runtime.index("ENTRYPOINT")
    assert 'ENTRYPOINT ["/usr/local/bin/api-entrypoint.sh"]' in runtime
    assert not re.search(r"(?m)^USER\s+(0|root)\b", runtime)


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell script")
def test_api_entrypoint_never_leaves_the_api_running_as_root(tmp_path):
    script = REPO / "deploy/docker/api-entrypoint.sh"
    data = tmp_path / "data"
    data.mkdir()
    (data / "left-by-an-old-root-run").write_text("x")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "ROARING_LION_DATA_DIR": str(data)}

    if os.geteuid() != 0:
        # Already non-root (Kubernetes runAsUser, image default): the command runs as that user, untouched.
        out = subprocess.run(["sh", str(script), "id", "-u"], capture_output=True, text=True, env=env, timeout=30)
        assert out.returncode == 0 and out.stdout.strip() == str(os.geteuid())
        return

    if not shutil.which("setpriv"):
        pytest.skip("setpriv is not installed")
    # Started as root: the data dir is handed over and the command runs as UID 10001.
    out = subprocess.run(["sh", str(script), "id", "-u"], capture_output=True, text=True, env=env, timeout=30)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "10001"
    assert data.stat().st_uid == 10001
    assert (data / "left-by-an-old-root-run").stat().st_uid == 10001
    # If the data dir cannot be prepared, nothing runs at all (the command is never started as root).
    broken = subprocess.run(
        ["sh", str(script), "id", "-u"],
        capture_output=True,
        text=True,
        timeout=30,
        env={**env, "ROARING_LION_DATA_DIR": "/proc/kraken-no-such-dir"},
    )
    assert broken.returncode != 0 and broken.stdout.strip() == ""
