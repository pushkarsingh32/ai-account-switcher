"""HTTPS must not depend on certificate files that exist only on the build Mac."""

import os
import subprocess
import sys

NO_SYSTEM_CERTS = dict(os.environ, SSL_CERT_FILE="/nonexistent", SSL_CERT_DIR="/nonexistent")


def _run(code: str) -> str:
    out = subprocess.run([sys.executable, "-c", code], env=NO_SYSTEM_CERTS, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_uses_macos_keychain_trust():
    assert _run("from claude_switcher import net; print(type(net.SSL_CONTEXT).__module__)").startswith("truststore")


def test_fallback_has_certificates_without_system_cert_paths():
    code = (
        "import sys; sys.modules['truststore'] = None\n"
        "from claude_switcher import net\n"
        "print(net.SSL_CONTEXT.cert_store_stats()['x509_ca'])"
    )
    assert int(_run(code)) > 100
