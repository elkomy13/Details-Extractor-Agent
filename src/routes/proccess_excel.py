
import os

from pathlib import Path
from fastapi import APIRouter, UploadFile, File
from fastapi.responses import JSONResponse

from Controllers.TransPolicyMatchController import TransPolicyMatchController

process_router = APIRouter()



## this endpoint is used to process the exel by extract from the description column a 3 fields: client_name, phone, policy code 
## and extract them using hardcoded rules and regex

@process_router.post("/process_excel")
async def process_excel(file: UploadFile = File(...)):
    try:
        input_dir = Path("/app/test-ori/input")
        output_dir = Path("/app/test-ori/output")

        input_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Save uploaded Excel file
        filename = Path(file.filename).name
        input_path = input_dir / filename

        with open(input_path, "wb") as input_file:
            input_file.write(await file.read())

        # Process Excel
        controller = TransPolicyMatchController()

        df = controller.process_excel(
            input_path=str(input_path),
            output_path=f"{output_dir}/{filename}_processed.xlsx",
            description_column="Description",
        )

        return JSONResponse(
            status_code=200,
            content={
                "message": "Excel file processed successfully",
                "input_path": str(input_path),
                "output_path": f"{output_dir}/{filename}_processed.xlsx",
            },
        )

    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"error": str(e)},
        )

    finally:
        await file.close()
