# Official Amap login SDK

- Source: `https://www.amap.com/assets/vendor/login-sdk/amap-login-core.umd.js`
- SDK version: `1.2.21` (the SDK's own `ppSDKVersion`)
- Retrieved: 2026-12-02, anonymously from the official public map site.
- SHA-256 of the retained UTF-8 file:
  `464f36d8c08a67575e837707371dd8f8983f6621e5cd77b1b687aaf580e7599c`

The official SDK source and its gateway encryption implementation are retained
without code changes. `login.py` loads it in an isolated Playwright context using
the website's production configuration. This asset contains no user credentials,
captured traffic, device identifiers, or QR challenge. SDK copyright and other
rights remain with its original owner.

The integration supports ordinary Amap web login. Successful web login alone is
not evidence that a UGC campaign or the Daren task center accepts the session.
