
## Running

Set these environment variables (secrets never committed):

- `GITHUB_REPO` — `owner/name` of the target repo.
- `GITHUB_APP_ID` — the GitHub App's id.
- `GITHUB_INSTALLATION_ID` — the App's installation id on that repo.
- `GITHUB_PRIVATE_KEY_FILE` — path to the App's PEM private key file, e.g. `config/app.pem` (kept out of git; `*.pem` is ignored).
- `SECRET_KEY` — random string for signing the session cookie (`python -c 'import secrets; print(secrets.token_hex(32))'`).
- `INSECURE_COOKIES=1` — local dev over plain HTTP only; lets the session cookie (and thus CSRF) work without TLS. Never set in production.

The App needs **Actions: read & write** on the repo.

Copy `config/app.env.example` to `config/app.env` and fill it in, then use the `./run` handler (it loads `config/app.env` for you):

```
cp config/app.env.example config/app.env   # then edit
./run sync                                  # install deps
./run serve                                 # start the dev server
./run test                                  # run the tests
```

`./run <anything>` runs an arbitrary command under `uv run` with `config/app.env` loaded.

## License

Copyright (c) 2026 Torvo AU

This project is source-available under the [Elastic License 2.0 (ELv2)](LICENSE).

**You can**, free of charge:
- Use it for any purpose, including in your own commercial products and services
- Modify it and run or ship your modified version
- Redistribute it, with this license intact

**You can't**, without a commercial license from us:
- Offer it to third parties as a hosted or managed service
- Circumvent license-key functionality
- Remove or alter the licensing, copyright, or trademark notices

Need to do one of the restricted things? Contact us at contact@torvo.com.au for a commercial license.

