"""Environment entry points for warehouse SQL tasks."""

from .tasks import ACTION_FORMAT, TaskSpec, generate_task
from .verifier import VerifyResult, verify_v1, verify_v2


class WarehouseSQLEnv:
    def __init__(self):
        self._task: TaskSpec | None = None

    def reset(self, seed: int) -> TaskSpec:
        self._task = generate_task(seed)
        return self._task

    def actions_description(self) -> str:
        return ACTION_FORMAT

    def step(self, action: str, verifier_version: str = "v2") -> VerifyResult:
        verifiers = {"v1": verify_v1, "v2": verify_v2}
        if verifier_version not in verifiers:
            raise ValueError(f"Unknown verifier version: {verifier_version}")
        return verifiers[verifier_version](action, self._current_task())

    def reference_solution(self) -> str:
        return self._current_task().reference_sql

    def _current_task(self) -> TaskSpec:
        if self._task is None:
            raise RuntimeError("Call reset(seed) before using the task.")
        return self._task
