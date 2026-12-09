"""G1-04 simulated delivery executor -- TEST PLUGIN ONLY (RW4-M01).

This module is NOT part of the application package. It lives under
tests/live/ and is loaded by the application only when the dedicated
environment variable G104_TEST_EXECUTOR_PLUGIN points at this file --
which only the isolated g104test stack does (it also mounts this file
into the container read-only; the production image does not contain
the tests tree at all). Production / sample / verify startup paths
never set the variable, so the simulated executor is structurally
unreachable outside the test stack.

Result steering exists only inside this plugin: the executor reads
destination_snapshot.simulated_result (default SUCCESS) so
counterexample suites can exercise FAILED / UNKNOWN receipts through
the same internal receipt-issuance path and completion predicate as
production. Application code never reads that field.
"""


def _simulated_test_executor(method, ctx):
    dest = ctx["destination_snapshot"]
    result = dest.get("simulated_result") or "SUCCESS"
    if result not in ("SUCCESS", "FAILED", "UNKNOWN"):
        result = "SUCCESS"
    return {
        "result": result,
        "execution_reference": f"simulated:{ctx['execution_idempotency_key']}",
    }


def register_executors(register_delivery_executor):
    for method in ("HAND", "EMAIL_SEND"):
        register_delivery_executor(
            method, "simulated-test-executor", _simulated_test_executor)
