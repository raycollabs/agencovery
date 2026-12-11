import sys

from examples.trade_flows.scenario import main

if __name__ == "__main__":
    # Sample: Run "python -m examples.outboxflow.run --dsn ...". Only the outbox flow runs.
    sys.exit(main([*sys.argv[1:], "--flows", "outbox"]))
