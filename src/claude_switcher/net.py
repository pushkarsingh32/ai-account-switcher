"""One HTTPS opener for the whole app.

The packaged app carries its own OpenSSL, which only looks for trusted
certificates at the build machine's Homebrew path, so on other Macs every
request failed verification. Verify through the macOS Keychain instead
(truststore): that also trusts roots added by IT, such as Zscaler or other
TLS-inspecting proxies. certifi's bundled list is the fallback.
"""

import ssl
import urllib.request

import certifi


def _make_context() -> ssl.SSLContext:
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # truststore missing or the Security framework unavailable
        return ssl.create_default_context(cafile=certifi.where())


SSL_CONTEXT = _make_context()


def urlopen(request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout, context=SSL_CONTEXT)
