"""可选的文字整理接口，统计依据和风险判断始终由本地程序生成。"""

import re

import httpx

from app.core import Settings


def draft_summary(facts: str, settings: Settings) -> tuple[str, str]:
    """只提交汇总数字，模型不可用时返回原始事实并标注来源。

    Args:
        facts: 不含台账内容、项目名称和人员信息的固定格式概述。
        settings: 显式启用的文本服务配置。

    Returns:
        周报导语及实际生成方式。
    """
    if not settings.summary_ai or not (
        settings.external_available or settings.private_available
    ):
        return facts, "本地模板"
    from app.governance.gate import outbound
    from app.knowledge.schemas import LibraryError

    try:
        from app.governance.gate import bind

        bind("周报汇总", [])
        with outbound(settings, "周报汇总", settings.text_model, facts) as route:
            if route == "private":
                from dataclasses import replace

                settings = replace(
                    settings, model_url=settings.private_url, model_key=settings.private_key
                )
            response = httpx.post(
                settings.model_url,
                headers={"Authorization": f"Bearer {settings.model_key}"},
                json={
                    "model": settings.text_model,
                    "messages": [
                        {
                            "role": "system",
                            "content": "用简短中文润色协调周报导语，保持全部阿拉伯数字、顺序和含义，不推测原因、责任或处置方式。",
                        },
                        {"role": "user", "content": facts},
                    ],
                },
                timeout=12,
            )
            # 只有响应成功、内容可解析且数字通过核验，才将本次调用记为成功。
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            if (
                not isinstance(content, str)
                or not content.strip()
                or len(content) > 500
                or re.findall(r"\d+", content) != re.findall(r"\d+", facts)
            ):
                raise LibraryError("周报摘要未通过核验", 502)
            return content.strip(), settings.text_model
    except LibraryError as exc:
        if exc.status == 403:
            return facts, f"本地模板（{exc}）"
    except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
        # 网络和响应异常均不记录消息体，避免凭据或模型返回内容进入日志。
        pass
    return facts, "本地模板（模型未返回可用结果）"
