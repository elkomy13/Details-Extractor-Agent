from Controllers.TransPolicyMatchController import TransPolicyMatchController
import logging
from fastapi import FastAPI
from routes.proccess_excel import process_router
from routes.extraction_agent import agent_router






app = FastAPI()



## this endpoint is used to process the exel by extract from the description column a 3 fields: client_name, phone, policy code 
## and extract them using hardcoded rules and regex

app.include_router(process_router)




## this endpoint is used to process the exel by extract from the description column a 3 fields: client_name, phone, policy code 
## and extract them using LLM
app.include_router(agent_router)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8006)