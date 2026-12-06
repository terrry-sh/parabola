# Ship built-in language support with declarative configuration

Parabola ships editor features and language defaults, with TOML for user settings and no scripting or plugin runtime. The first language-ready release includes highlighting and LSP integration for Python, Rust, Markdown, YAML, TOML, and JSON; it provides ty and Ruff through the Parabola install and discovers external servers for the other languages. Additional Python servers are configurable, with Ruff as the default provider for lint diagnostics, fixes, and formatting.
