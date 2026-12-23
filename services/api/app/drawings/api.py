"""Read DWG uploads independently of company identification."""
from pathlib import Path
import tempfile

from fastapi import APIRouter, File, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from .backend import DrawingReadError, MAX_DWG_BYTES, validate_content
from .reader import read_drawing, to_parsed_report

router = APIRouter(tags=["CAD 图纸读取"])
_STATUS = {"dwg_backend_unavailable": 503, "oda_backend_unavailable": 503, "dwg_busy": 429, "dwg_timeout": 504,
           "invalid_dwg": 415, "dwg_too_large": 413, "dwg_output_too_large": 413,
           "dwg_io_error": 500}


@router.post("/drawings/read", summary="读取 DWG 文字、标注和图层，保留实体出处")
async def read_uploaded_drawing(file: UploadFile = File(..., description="一份 DWG，最大 64 MiB；无需企业名称")):
    try:
        filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        if not filename or len(filename) > 255 or any(ord(c) < 32 for c in filename) or Path(filename).suffix.lower() != ".dwg":
            raise HTTPException(415, detail="请上传 DWG 图纸")
        content = await file.read(MAX_DWG_BYTES + 1)
        validate_content(content)
        with tempfile.TemporaryDirectory(prefix="dwg-upload-") as directory:
            source = Path(directory) / "upload.dwg"
            source.write_bytes(content)
            drawing = await run_in_threadpool(read_drawing, source, filename=filename)
        return {"drawing": drawing.model_dump(mode="json"),
                "parsed_report": to_parsed_report(drawing).model_dump(mode="json")}
    except DrawingReadError as exc:
        raise HTTPException(_STATUS.get(exc.code, 422), detail={"code": exc.code, "message": str(exc)}) from exc
    except OSError as exc:
        raise HTTPException(500, detail="图纸临时文件无法保存") from exc
    finally:
        await file.close()
