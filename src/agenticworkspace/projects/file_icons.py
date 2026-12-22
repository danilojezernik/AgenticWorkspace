"""Colored file icons (DESIGN.md §2.9): a selection from Material Icon Theme (`material-icon-theme@5.41.0`, MIT).

The mapping is a selection from the package manifest (`dist/material-icons.json`) for the editor's languages and
common files; the SVG files are in `assets/file-icons/` (with the license). The icon name is the key `fi-<icon>`:
`icons.body_html` maps it to the class `aw-fi aw-fi-<icon>`, and the stylesheet draws an image (not a mask), so the
icon keeps its colors. Icons in `LIGHT` have a variant `<icon>_light.svg` for light themes. Folders stay
single-color Lucide icons (`folder`).
"""
from __future__ import annotations

PREFIX = "fi-"
DEFAULT = "file"

# exact file names (lowercase) — they win over the extension
NAMES: dict[str, str] = {
    ".bash_profile": "console", ".bashrc": "console", ".dockerignore": "docker", ".editorconfig": "editorconfig",
    ".env": "tune", ".eslintrc.json": "eslint", ".gitattributes": "git", ".gitconfig": "git", ".gitignore": "git",
    ".gitmodules": "git", ".npmrc": "npm", ".nvmrc": "nodejs", ".pre-commit-config.yaml": "pre-commit",
    ".prettierrc": "prettier", ".profile": "console", ".python-version": "python-misc", ".zshrc": "console",
    "agents.md": "agent", "changelog.md": "changelog", "claude.md": "claude", "cmakelists.txt": "cmake",
    "compose.yaml": "docker", "compose.yml": "docker", "containerfile": "docker", "docker-compose.yaml": "docker",
    "docker-compose.yml": "docker", "dockerfile": "docker", "eslint.config.js": "eslint", "gemfile": "gemfile",
    "gnumakefile": "makefile", "go.mod": "go-mod", "go.sum": "go-mod", "jenkinsfile": "jenkins",
    "jsconfig.json": "jsconfig", "license": "license", "license.md": "license", "license.txt": "license",
    "makefile": "makefile", "nginx.conf": "nginx", "package-lock.json": "nodejs", "package.json": "nodejs",
    "pipfile": "python-misc", "pnpm-lock.yaml": "pnpm", "podfile": "ruby", "poetry.lock": "poetry",
    "procfile": "heroku", "pyproject.toml": "python-misc", "rakefile": "ruby", "readme": "readme",
    "readme.md": "readme", "readme.txt": "readme", "requirements.txt": "python-misc",
    "tailwind.config.js": "tailwindcss", "tailwind.config.ts": "tailwindcss", "tsconfig.json": "tsconfig",
    "uv.lock": "uv", "vagrantfile": "vagrant", "vite.config.js": "vite", "vite.config.ts": "vite",
    "yarn.lock": "yarn",
}

# extensions without the dot, also compound ones (`d.ts`, `test.ts`); the longest match wins
EXTENSIONS: dict[str, str] = {
    "7z": "zip", "asm": "assembly", "astro": "astro", "avi": "video", "avif": "image", "bash": "console",
    "bat": "console", "bib": "bibliography", "bmp": "image", "c": "c", "cc": "cpp", "cfg": "settings",
    "cjs": "javascript", "cl": "lisp", "clj": "clojure", "cljc": "clojure", "cljs": "clojure", "cls": "tex",
    "cmake": "cmake", "cmd": "console", "coffee": "coffee", "conf": "settings", "cpp": "cpp", "cr": "crystal",
    "crt": "certificate", "cs": "csharp", "csproj": "visualstudio", "css": "css", "csv": "table",
    "cts": "typescript", "cu": "cuda", "cuh": "cuda", "cxx": "cpp", "d": "d", "d.ts": "typescript-def",
    "dart": "dart", "db": "database", "diff": "diff", "dll": "dll", "dockerfile": "docker", "edn": "clojure",
    "elm": "elm", "env": "tune", "erb": "ruby", "erl": "erlang", "ex": "elixir", "exe": "exe", "exs": "elixir",
    "f": "fortran", "f03": "fortran", "f90": "fortran", "f95": "fortran", "feature": "cucumber", "flac": "audio",
    "for": "fortran", "fs": "fsharp", "fsi": "fsharp", "fsx": "fsharp", "gif": "image", "gitignore": "git",
    "go": "go", "gql": "graphql", "gradle": "gradle", "graphql": "graphql", "groovy": "groovy", "gz": "zip",
    "h": "h", "hbs": "handlebars", "hcl": "hcl", "hh": "hpp", "hpp": "hpp", "hrl": "erlang", "hs": "haskell",
    "htm": "html", "html": "html", "http": "http", "hx": "haxe", "hxx": "hpp", "ico": "image", "ini": "settings",
    "ino": "arduino", "ipynb": "jupyter", "j2": "jinja", "jade": "pug", "java": "java", "jinja": "jinja",
    "jl": "julia", "jpeg": "image", "jpg": "image", "js": "javascript", "json": "json", "json5": "json",
    "jsonc": "json", "jsx": "react", "key": "key", "ksh": "console", "kt": "kotlin", "kts": "kotlin", "less": "less",
    "lhs": "haskell", "liquid": "liquid", "lisp": "lisp", "lock": "lock", "log": "log", "lsp": "lisp", "lua": "lua",
    "m": "objective-c", "md": "markdown", "mdx": "mdx", "mjs": "javascript", "ml": "ocaml", "mli": "ocaml",
    "mm": "objective-cpp", "mov": "video", "mp3": "audio", "mp4": "video", "mts": "typescript", "nim": "nim",
    "njk": "nunjucks", "ogg": "audio", "otf": "font", "pas": "pascal", "patch": "git", "pdf": "pdf", "pem": "key",
    "php": "php", "phtml": "php", "pl": "perl", "pm": "perl", "png": "image", "prisma": "prisma",
    "properties": "settings", "proto": "proto", "ps1": "powershell", "psd1": "powershell", "psm1": "powershell",
    "pug": "pug", "pxd": "python", "py": "python", "pyi": "python", "pyw": "python", "pyx": "python", "r": "r",
    "rar": "zip", "rb": "ruby", "rkt": "racket", "rmd": "r", "rs": "rust", "s": "assembly", "sas": "sas",
    "sass": "sass", "sbt": "sbt", "sc": "scala", "scala": "scala", "scm": "scheme", "scss": "sass", "sh": "console",
    "sln": "visualstudio", "sol": "solidity", "spec.js": "test-js", "spec.jsx": "test-jsx", "spec.ts": "test-ts",
    "spec.tsx": "test-jsx", "sql": "database", "sqlite": "database", "ss": "scheme", "sty": "tex", "styl": "stylus",
    "sv": "verilog", "svelte": "svelte", "svg": "svg", "svh": "verilog", "swift": "swift", "tar": "zip",
    "tcl": "tcl", "test.js": "test-js", "test.jsx": "test-jsx", "test.ts": "test-ts", "test.tsx": "test-jsx",
    "tex": "tex", "tf": "terraform", "toml": "toml", "ts": "typescript", "tsv": "table", "tsx": "react_ts",
    "ttf": "font", "twig": "twig", "txt": "document", "vb": "visualstudio", "vbs": "visualstudio", "vhd": "verilog",
    "vhdl": "verilog", "vue": "vue", "wasm": "webassembly", "wat": "webassembly", "wav": "audio", "webm": "video",
    "webp": "image", "woff": "font", "woff2": "font", "xml": "xml", "xsd": "xml", "xsl": "xml", "yaml": "yaml",
    "yml": "yaml", "zig": "zig", "zip": "zip", "zsh": "console",
}

# icons with a variant for light themes
LIGHT: frozenset[str] = frozenset({
    "crystal", "hcl", "jinja", "pnpm", "toml",
})


def icon_key(name: str) -> str:
    """Icon for a file name: exact name, Dockerfile.* / .env.*, then the longest extension (`a.test.ts` → `test.ts`)."""
    low = name.lower()
    if low in NAMES:
        return NAMES[low]
    if low.startswith(("dockerfile.", "containerfile.")):
        return EXTENSIONS["dockerfile"]
    if low.startswith(".env."):
        return NAMES[".env"]
    parts = low.split(".")
    for i in range(1, len(parts)):
        key = ".".join(parts[i:])
        if key in EXTENSIONS:
            return EXTENSIONS[key]
    return DEFAULT


def file_icon(name: str) -> str:
    """Icon name for `ui.icon` (`fi-<icon>`)."""
    return PREFIX + icon_key(name)


def all_icons() -> list[str]:
    """All icons the mapping can return (for the stylesheet and tests)."""
    return sorted(set(NAMES.values()) | set(EXTENSIONS.values()) | {DEFAULT})
