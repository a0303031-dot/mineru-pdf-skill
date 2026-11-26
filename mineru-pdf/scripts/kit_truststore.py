"""mineru-kit wrapper: verify TLS with the operating system's certificate validation (truststore).

Only needed behind a corporate TLS-inspection proxy. Some proxy certificates lack
a Subject Key Identifier, and Python 3.13's default VERIFY_X509_STRICT rejects them,
so `mineru-kit models download` fails with CERTIFICATE_VERIFY_FAILED.
truststore uses the OS validation instead, which accepts the proxy root installed there.
Only needed for `models download`; parsing runs offline.

Usage (inside the MinerU venv, with truststore installed):
    python kit_truststore.py models download --tier basic --source huggingface
"""
import sys

import truststore

truststore.inject_into_ssl()

from mineru.kit.main import main  # noqa: E402

sys.exit(main())
