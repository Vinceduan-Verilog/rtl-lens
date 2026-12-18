"""Linux-only exec trampoline. Bound the vendor reader before its runtime loads."""

import os
import sys


def main():
    import resource

    memory, seconds, file_bytes = map(int, sys.argv[1:4])
    executable = sys.argv[4]
    for kind, cap in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_AS, memory),
        (resource.RLIMIT_CPU, seconds),
        (resource.RLIMIT_FSIZE, file_bytes),
    ):
        inherited = resource.getrlimit(kind)
        limit = min([cap] + [v for v in inherited if v != resource.RLIM_INFINITY])
        resource.setrlimit(kind, (limit, limit))
    os.umask(0o077)
    os.execv(executable, sys.argv[4:])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, OverflowError):
        sys.stderr.write("guard\n")
        sys.exit(125)
