# Runtime third-party inventory

Source of facts: `Containerfile`, `workshop/pins.txt`, `workshop/python.lock`, `cli-pins.json`, the requirements files, `requirements.lock`, which the Containerfile installs, and package metadata read from an image built from this tree. This is an inventory of the build instructions, not a resolved image SBOM. Direct downloads, bundled components and direct install requirements each have a row. Resolved indirect dependencies are not enumerated here; an image built for 0.99.1 held about 100 Python distributions, 130 npm packages and 650 OS packages.

Where each licence cell comes from:

- **Python and npm packages:** what the installed package declares in its own metadata, read from a built image. Each package's licence file is installed with it inside the image.
- **uv, Qdrant, llama.cpp and Codex CLI**, which the build downloads as binaries: the licence file published with the pinned version. Copies are in `licenses/` beside this file and are installed with it under `/opt/bob/deploy/runtime/licenses/`.
- **Claude Code:** the statement in `cli-pins.json`.
- **Chromium headless shell:** Playwright downloads it without a licence file. `licenses/chromium-LICENSE.txt` is the `LICENSE` file of the Chromium source at tag 141.0.7390.16, the version Playwright revision 1191 installs. That file covers Chromium's own code only. The binary also contains third-party components under their own licences. Chromium lists them on its credits page, which the headless shell does not carry and which is not copied here.
- **Everything else** says **Not declared in build inputs** rather than infer a licence from a project name. Inside the image, each OS package has its own `/usr/share/doc/<package>/copyright`, and the managed Python runtime has its `LICENSE.txt`.

This is not a complete licence inventory. That needs the resolved image: the Python packages are fixed by `requirements.lock`, but the OS packages and indirect npm packages differ from build to build.

**Claude Code is proprietary Anthropic software, not covered by this repository licence.** The pin states that product preinstallation is subject to Anthropic Commercial Terms and conditions in [Anthropic legal/compliance documentation](https://code.claude.com/docs/en/legal-and-compliance); individual subscription use also follows applicable Consumer Terms. This records the pin's statement and makes no legal assessment.

| Name | Version selected by build | Origin | Licence / terms | Verification specified by build |
| --- | --- | --- | --- | --- |
| python-telegram-bot | 22.8 | Python package index, Telegram channel runtime | LGPL-3.0-only; bundled `licenses/python-telegram-bot-LGPL-3.0.txt` and incorporated GPL text `licenses/python-telegram-bot-GPL-3.0.txt` | Exact direct version in `bobclaw-telegram/requirements-runtime.txt`; licence texts copied from installed 22.8 distribution |
| discord.py | 2.7.1 | Python package index, Discord phone runtime | MIT | Exact direct version in `bobclaw-telegram/requirements-runtime.txt` |
| iroh | 2.0.0 | Python package index, phone-link runtime (includes the compiled iroh library) | MIT OR Apache-2.0 (the package metadata names no licence; both licence files are installed with it) | Exact direct version in `bobclaw-phone/requirements-runtime.txt` |
| audioop-lts | 0.2.2 | Python package index, Discord runtime dependency | PSF-2.0 | Exact direct version in `bobclaw-telegram/requirements-runtime.txt` |
| Ubuntu base image | 24.04 (tag; no digest) | ubuntu:24.04 container registry image | Not declared in build inputs | Registry pull; no content digest pinned |
| uv | 0.13.6 | github.com/astral-sh/uv releases | MIT OR Apache-2.0 (`licenses/uv-LICENSE-MIT.txt`, `licenses/uv-LICENSE-APACHE.txt`) | fetch-checked SHA256 |
| Qdrant | 1.18.0 | github.com/qdrant/qdrant releases | Apache-2.0 (`licenses/qdrant-LICENSE.txt`) | fetch-checked SHA256 |
| llama.cpp server and lib*.so* | b11747 | github.com/ggml-org/llama.cpp releases | MIT (`licenses/llama.cpp-LICENSE.txt`) | Archive fetch-checked SHA256; server existence and backend check |
| Codex CLI and codex-code-mode-host | rust-v0.180.0 | github.com/openai/codex releases | Apache-2.0 (`licenses/codex-LICENSE.txt`, `licenses/codex-NOTICE.txt`) | fetch-checked SHA256; binary discovery |
| Claude Code CLI | 2.1.358 linux-x64 | downloads.claude.ai/claude-code-releases | Proprietary Anthropic Claude Code; Anthropic Commercial Terms for product preinstallation; applicable Consumer Terms for individual subscription use | fetch-checked SHA256 and exact 326460080-byte length; root:root, 0755 |
| Node.js with npm (workshop) | 26.15.1, npm 11.21.3 | nodejs.org/dist | MIT and the licences of its parts (`/opt/bob/.venv/workshop/node/LICENSE`) | fetch-checked SHA256 |
| TypeScript with its Linux program (workshop) | 7.1.2 | registry.npmjs.org | Apache-2.0 | fetch-checked SHA256 |
| ripgrep (workshop) | 16.0.0 | github.com/BurntSushi/ripgrep releases | MIT OR Unlicense (files beside the program) | fetch-checked SHA256 |
| GNU make (workshop) | 4.4.1, built from source | ftp.gnu.org | GPL-3.0-or-later (`/opt/bob/.venv/workshop/make/COPYING`) | fetch-checked SHA256 of the source |
| GCC, binutils, glibc and their libraries (workshop) | Ubuntu 24.04 release packages, exact versions in `workshop/pins.txt` | archive.ubuntu.com, unchanged files | GPL-3.0 with the GCC runtime exception, GPL-3.0, LGPL-2.1, LGPL-3.0, MIT, Zlib; each package's own text in `/opt/bob/.venv/workshop/cc/licenses/` | fetch-checked SHA256 for each package |
| pytest, ruff, pip and their parts (workshop) | exact versions in `workshop/python.lock` | Python package index | MIT; packaging: Apache-2.0 OR BSD-2-Clause; Pygments: BSD-2-Clause | Exact version and SHA256; --require-hashes |
| Managed Python runtime | 3.13 (patch not pinned) | uv python install (download origin not specified) | Not declared in build inputs | uv installer; no explicit runtime digest in these inputs |
| Qwen3-Embedding-4B-Q4_K_M.gguf | 4B Q4_K_M (resolve/main; revision not pinned) | huggingface.co/Qwen/Qwen3-Embedding-4B-GGUF | Not declared in build inputs | Install-time fetch-checked SHA256 from build-configured model catalog; not downloaded/bundled during image build |
| Qwen3-Embedding-0.6B-Q8_0.gguf | 0.6B Q8_0 (resolve/main; revision not pinned) | huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF | Not declared in build inputs | Install-time fetch-checked SHA256 from build-configured model catalog; not downloaded/bundled during image build |
| @modelcontextprotocol/server-filesystem | 2025.8.21 | npm (registry not specified) | MIT | Exact direct version; no committed lockfile or explicit digest in build |
| @playwright/mcp | 0.0.40 | npm (registry not specified) | Apache-2.0 | Exact direct version; no committed lockfile or explicit digest in build |
| playwright | 1.56.0-alpha-1758750661000 | npm (registry not specified) | Apache-2.0 | Exact direct version; no committed lockfile or explicit digest in build |
| playwright-core | 1.56.0-alpha-1758750661000 | npm (registry not specified) | Apache-2.0 | Exact direct version; no committed lockfile or explicit digest in build |
| Chromium headless shell | Playwright revision 1191 (Chromium 141.0.7390.16) | playwright install --with-deps --only-shell chromium (download URL not specified) | BSD-3-Clause for Chromium's own code (`licenses/chromium-LICENSE.txt`); bundled third-party components not listed here | Expected executable path test; no SHA256 pinned here |
| ca-certificates | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| curl | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| systemd | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| systemd-sysv | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| kmod | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| dbus | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| postgresql-16 | 16 series; package revision unpinned | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| redis-server | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| git | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| openssh-client | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| sudo | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| locales | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| libgomp1 | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| libstdc++6 | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| libcurl4t64 | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| nftables | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| iproute2 | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| acl | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| procps | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| nodejs | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| npm | Unpinned Ubuntu 24.04 package | apt repositories configured by Ubuntu base image | Not declared in build inputs | apt-get; no package version or content hash specified by build |
| aiohttp | >=3.9,<3.14 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache-2.0 AND MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| aiohttp-cors | >=0.7 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache Software License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| aiosqlite | >=0.19 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| asyncpg | >=0.29 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache-2.0 | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| blake3 | >=0.4 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | CC0-1.0 OR Apache-2.0 | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| python-dotenv | >=1.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | BSD-3-Clause | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| langgraph | >=0.2 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| langchain-core | >=0.3 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| langchain-openai | >=0.2 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| httpx | >=0.28,<1 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | BSD License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| langchain-mcp-adapters | >=0.3 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| mcp | >=1.30.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| PyJWT | >=2.0; >=2.8 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pydantic | >=2.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pyyaml | >=6.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| sympy | >=1.13,<2 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | BSD (declared in 1.14.0 metadata; mpmath dependency BSD) | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pint | >=0.24,<1 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | BSD-3-Clause (declared in 0.26.2 metadata; flexcache BSD, flexparser BSD-3-Clause) | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| python-dateutil | >=2.8 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | BSD-3-Clause (declared in installed metadata) | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| tzdata | unpinned | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache-2.0 | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| croniter | >=2,<7 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| anthropic | >=0.39 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache Software License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| redis | >=5.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| python-frontmatter | >=1,<2 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| markdown-it-py | >=3,<4 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| tiktoken | >=0.5,<1 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| tree-sitter, and its grammars tree-sitter-javascript, -typescript, -rust, -go, -java | >=0.25,<1; >=0.25,<1; >=0.23,<1; >=0.24,<1; >=0.25,<1; >=0.23,<1 | uv pip install from `requirements.lock` (index not specified); ranges from core requirements | MIT (declared in the metadata of 0.27.0, 0.25.0, 0.23.2, 0.24.2, 0.25.0, 0.23.5) | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| cl100k_base word list | the file tiktoken 0.14.0 asks for | openaipublic.blob.core.windows.net/encodings, copied into `bobclaw-core/core/memory/tiktoken/` | Not declared with the file; the tiktoken package that names it is MIT | tiktoken checks its built-in SHA256 at every start |
| qdrant-client | >=1.12 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache Software License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pytest | >=7.4; >=7.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pytest-asyncio | >=0.23 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache-2.0 | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pytest-socket | >=0.7 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| aioresponses | >=0.7 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| jinja2 | >=3.1 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | BSD License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| watchdog | >=4.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache-2.0 | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| bcrypt | >=4.0 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | Apache Software License | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| pyotp | >=2.9 | uv pip install from `requirements.lock` (index not specified); range from core/gateway requirements | MIT | Exact version and SHA256 in `requirements.lock`; --require-hashes |
| Resolved OS, Python and npm transitive dependencies; Playwright --with-deps OS additions | Resolved at build time; not enumerated/pinned by inputs | apt / uv / npm / Playwright dependency resolvers | Not declared in build inputs | No complete resolved inventory or explicit dependency hashes in these build inputs |

`fetch-checked.sh` checks the configured SHA256 before installing an artifact. Model URLs and digests are build arguments persisted for an owner-selected download at setup time. None of the missing pins, lockfiles or licence metadata above is supplied by adding this inventory.
