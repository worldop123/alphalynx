"""IF -> THEN 条件自动化引擎与宏观经济事件日历评估器。"""

from alphalynx_engine.automation.engine import (
    AUTOMATION_TEMPLATES,
    AutomationEvalSnapshot,
    AutomationEvaluationOutcome,
    ConditionAutomationEngine,
    compute_macro_countdown_minutes,
)

__all__ = [
    "AUTOMATION_TEMPLATES",
    "AutomationEvalSnapshot",
    "AutomationEvaluationOutcome",
    "ConditionAutomationEngine",
    "compute_macro_countdown_minutes",
]
