import os

from pathlib import Path
from fastapi import APIRouter, UploadFile, File
from fastapi.responses import JSONResponse

from Controllers.TransPolicyMatchController import TransPolicyMatchController
from Controllers.ExtractionAgent import ExtractionAgent
import pandas as pd

agent_router = APIRouter()

@agent_router.get("/extract_data")
async def extract_data():
    
  try:

        input_path = Path("/app/test-ori/input/ManualBankStatment.xlsx")

        # Process Excel
        agent = ExtractionAgent(
            
        )

        description = pd.read_excel(input_path)["Description"]

        if len(description) == 0:
            return JSONResponse(
                status_code=400,
                content={"error": "No data found in the Description column."},
            )
        
        results = []
        for i in range(len(description)):
            result = agent.extract(description.iloc[i])
            results.append(result)           
            print(f"Extracted Data for row {i}: {result}")


        output_df = pd.DataFrame(results)
        output_dir = Path("/app/test-ori/output")
        output_dir.mkdir(parents=True, exist_ok=True)
        output_df.to_excel(f"{output_dir}/output.xlsx", index=False)
    

        return JSONResponse(
            status_code=200,
            content={
                "output_path": Path("app/test-ori/output/output.xlsx")
            },
        )

  except Exception as e:
      return JSONResponse(
          status_code=500,
          content={"error": str(e)},
      )
