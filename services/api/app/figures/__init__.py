"""图件生成：占位识别、LLM 关系规划、确定性校验、Pillow 渲染与 docx 插图。

结构化图件（响应程序图、组织图、流程图）由 LLM 只补文案与关系；位置类
地图用运行目录里的厂址坐标和丰图受体结果直接拼天地图底图；平面布置、
管网、疏散路线等真实底图只登记占位，不由模型代画。
"""
from app.figures.contracts import FigureRecord, Placeholder
from app.figures.service import insert_index, load_index, plan_figures, render_index

__all__ = [
    "FigureRecord",
    "Placeholder",
    "insert_index",
    "load_index",
    "plan_figures",
    "render_index",
]
