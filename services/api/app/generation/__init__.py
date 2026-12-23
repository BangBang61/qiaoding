"""多阶段报告生成编排：调 WeKnora 智能体按 13 个阶段生成预案内容。

模块边界：
- weknora_client：WeKnora HTTP 客户端（纯标准库，无 CLI 依赖）
- stages：13 个阶段定义与需求文档加载
- orchestrator：拼 query、逐阶段生成、写版本库（无 CLI 依赖）
- service：指定任务资料包、分章执行与结果归档
- api / cli：HTTP与命令行入口，共用编排及客户端
"""
