"""Code blocks copied from open-source projects, kept apart from Koan's own code.

Koan reuses external code by copying a bounded block, never by adding a dependency.
Every copied file carries a header naming its origin, commit, upstream lines, SPDX
licence and Koan's changes; NOTICES.md lists it and holds the licence texts. The
gate ``source/tests/test_third_party_headers.py`` refuses a file without a complete
header, under a licence other than MIT, BSD-2-Clause, BSD-3-Clause or Apache-2.0,
missing from NOTICES.md, or importing anything beyond the standard library,
``numpy`` and, by relative import, other catalogue files. Rules: README.md next to
this file.

The package is reachable under two names: ``third_party`` where ``source/src/mind``
is on the path (the core, tests) and ``mind.third_party`` where ``source/src`` is
(instruments such as resource-graph). Files inside import each other only
relatively, so a block works under either name.
"""
