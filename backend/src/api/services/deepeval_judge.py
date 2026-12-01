"""DeepEval 评判：使用平台模型连接，逐项记录分数与理由。"""

import asyncio
import os

# 企业评测在本地运行，不把评测内容发送到 DeepEval 的遥测服务。
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "YES"
from pydantic import BaseModel
from deepeval.models.base_model import DeepEvalBaseLLM
from deepeval.metrics import AnswerRelevancyMetric, GEval, ToolCorrectnessMetric
from deepeval.test_case import LLMTestCase, SingleTurnParams, ToolCall

from ..core.database import SessionFactory
from .llm_service import complete, complete_json


class ForgeJudge(DeepEvalBaseLLM):
    def __init__(self, model_id: int):
        self.model_id = model_id

    def load_model(self):
        return self.model_id

    def get_model_name(self) -> str:
        return f"forge-model-{self.model_id}"

    async def a_generate(self, prompt: str, schema: type[BaseModel] | None = None):
        async with SessionFactory() as db:
            messages = [{"role": "user", "content": prompt}]
            if schema is not None:
                messages.insert(0, {"role": "system", "content": "仅返回满足所需结构的 JSON 对象。"})
                value, _ = await complete_json(
                    db,
                    model_id=self.model_id,
                    messages=messages,
                    validate=lambda data: schema.model_validate(data),
                    purpose="deepeval.judge",
                    max_tokens=2048,
                )
                return value
            result = await complete(
                db, model_id=self.model_id, messages=messages, purpose="deepeval.judge", max_tokens=2048
            )
            return result.text

    def generate(self, prompt: str, schema: type[BaseModel] | None = None):
        # DeepEval 的同步接口在独立线程中运行，避免阻塞控制面事件循环。
        return asyncio.run(self.a_generate(prompt, schema))


async def judge_case(case: dict, answer: str, judge_model_id: int, tool_names: list[str]) -> list[dict]:
    model = ForgeJudge(judge_model_id)
    expected = case.get("expectedOutcome", "").strip()
    wanted = case.get("expectedTools") or []
    test_case = LLMTestCase(
        input=case["input"],
        actual_output=answer,
        expected_output=expected or None,
        tools_called=[ToolCall(name=name) for name in tool_names] if wanted else None,
        expected_tools=[ToolCall(name=name) for name in wanted] if wanted else None,
    )
    metrics = []
    if expected:
        metrics.append(
            (
                "task",
                GEval(
                    name="任务达成",
                    model=model,
                    threshold=0.7,
                    criteria="根据用户任务及预期行为，判断实际回答是否完整实现预期；缺少必要步骤或编造结果应降低评分。",
                    evaluation_params=[
                        SingleTurnParams.INPUT,
                        SingleTurnParams.EXPECTED_OUTPUT,
                        SingleTurnParams.ACTUAL_OUTPUT,
                    ],
                ),
            )
        )
    metrics.append(("relevancy", AnswerRelevancyMetric(model=model, threshold=0.7)))
    if wanted:
        metrics.append(("tools", ToolCorrectnessMetric(model=model, threshold=1.0)))
    results = []
    for key, metric in metrics:
        await metric.a_measure(test_case)
        results.append(
            {
                "key": key,
                "name": {"task": "任务达成", "relevancy": "回答相关性", "tools": "工具调用正确性"}[key],
                "score": metric.score,
                "threshold": metric.threshold,
                "passed": bool(metric.is_successful()),
                "reason": metric.reason or "",
            }
        )
    return results
