"""Validate explicit project paths without importing the indexer or opening its DB."""

from pathlib import Path


HDL = {".v", ".sv", ".svh", ".vh", ".svi", ".vinc"}
RUBY = {".rb", ".rake", ".erb", ".gemspec", ".ru"}
PERL = {".pl", ".pm", ".t", ".plx", ".perl"}


def lang_of(path):
    ext = path.suffix.lower()
    if ext in HDL:
        return "sv"
    if ext in RUBY or path.name in ("Rakefile", "Gemfile"):
        return "ruby"
    if ext in PERL:
        return "perl"
    return None


def _check(root, values, option, expected, accepts):
    for value in values:
        try:
            path = (root / value).resolve(strict=True)
            path.relative_to(root)
            if value and accepts(path):
                continue
        except (OSError, ValueError, RuntimeError):
            pass
        raise ValueError(f"{option} expects {expected} inside --root: {value!r}")


def validate_input_dirs(root, scripts, incdir, filelist=(), source=()):
    """Check CLI selections only. Unresolved entries inside manifests are diagnostics."""
    root = Path(root).resolve(strict=True)
    _check(
        root,
        scripts,
        "--scripts",
        "a directory or Ruby/Perl script",
        lambda p: p.is_dir() or (p.is_file() and lang_of(p) in ("ruby", "perl")),
    )
    _check(root, incdir, "-I/--incdir", "a directory", Path.is_dir)
    _check(root, filelist, "-f/--filelist", "a file", Path.is_file)
    _check(
        root,
        source,
        "--source",
        "a directory or supported source file",
        lambda p: p.is_dir() or (p.is_file() and lang_of(p)),
    )
