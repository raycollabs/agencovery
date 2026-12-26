import sys

from agencovery.demo.worker import claim_with_wait, forbid_network, main

__all__ = ["claim_with_wait", "forbid_network", "main"]

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
