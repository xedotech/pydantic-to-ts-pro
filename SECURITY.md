# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| 3.x (latest) | Yes |
| < 3.0 | No |

## Important Security Consideration

`pydantic-to-ts-pro` imports target Python modules or files in order to inspect Pydantic v2 `BaseModel` definitions.
Only run the CLI against trusted Python modules and files, as importing a Python module executes its top-level module code.

## Reporting a Vulnerability

If you discover a security vulnerability, please do not open a public issue.
Instead, email **Oviezibe.official@gmail.com** or open a private security advisory on GitHub with:

- A description of the vulnerability and potential impact
- Minimal steps or a reproducible Pydantic model snippet demonstrating the issue
- Your environment details (OS, Python version, Pydantic version)

We aim to acknowledge reports within 48 hours and provide a fix or mitigation guidance promptly.
