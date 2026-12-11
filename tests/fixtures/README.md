# Test data

`test-proxy-cert.pem` and `test-proxy-key.pem` are a self-signed certificate
and key for 127.0.0.1, used only by `tests/test_stop.py` to run a local TLS
proxy. They protect nothing and must not be used anywhere else.
