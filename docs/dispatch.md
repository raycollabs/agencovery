# Controlled external actions

Call `EffectRunner.run_external` for an operation that can cross checkpoints. Assign one stable
business ID within each tenant and run. For example, reserve lot 2 with operation ID R31.
Use the same ID after a restart. A different quantity or resource with R31 causes OPERATION_CONFLICT.
A new run has a new provider key. Use a provider-level business constraint for cross-run deduplication.

The engine saves the intent first. Built-in stores check tenant, generation, active lease and
cancellation immediately before dispatch. A custom store without check_dispatch uses a heartbeat
that can renew the lease. The gateway receives a DispatchContext and a read-only cancellation signal.
Start the lease keeper for long calls. Pass an absolute monotonic deadline. The earlier deadline wins.
A cooperative gateway must check the signal during work and bound network waits.
A legacy callback can continue after timeout. A socket timeout cannot retract a submitted action.

The provider must enforce the key, input identity and current generation atomically with acceptance.
A database check alone leaves a race after the check. A gateway that tracks the highest generation
can reject old calls only after it learns of the takeover. No exactly-once guarantee applies.
For an unknown result, reconcile by provider key. Keep the operation in review when the provider
cannot establish the result or the key expires. Never assume that a timeout proves failure.

The older run_effect API uses a segment and step key. Its callback receives the key and must
implement downstream controls. OperationRegistry is an in-memory helper. It cannot preserve
authority across restarts. HttpProviderClient implements the local test protocol. Provide an
authenticated gateway and a matching reconciler for production.
