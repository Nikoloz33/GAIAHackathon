"""Payments service: the ONLY component that talks to a bank or PSP.

Rails (behind one rail-neutral interface):
- tbc_mock      mock TBC tPay (mock_tbc/), real tPay API shape, deterministic failure injection
- flitt_sandbox real Flitt sandbox (public test merchant 1549901), hosted checkout, saved card (rectoken),
                preauth + capture, verified reverse. Production credentials are refused.
"""
