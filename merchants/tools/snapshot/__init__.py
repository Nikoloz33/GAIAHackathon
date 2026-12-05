"""One-time, read-only catalog snapshots of Georgian shops (CLAUDE.md §7.11). Never called during the demo.

    uv run python -m merchants.tools.snapshot discover --shop zoommer   # Playwright: log the JSON APIs a page calls
    uv run python -m merchants.tools.snapshot collect [--shop X]        # fetch (cached, polite) + normalise
    uv run python -m merchants.tools.snapshot report                    # counts + demo-coverage checks
"""
