import os
from dotenv import load_dotenv
from hindsight_client import Hindsight

load_dotenv()
print("Keys found:", bool(os.getenv("HINDSIGHT_BASE_URL")),
      bool(os.getenv("HINDSIGHT_API_KEY")), bool(os.getenv("GROQ_API_KEY")))

client = Hindsight(base_url=os.getenv("HINDSIGHT_BASE_URL"),
                   api_key=os.getenv("HINDSIGHT_API_KEY"))
BANK = "opslore-test"
try:
    client.create_bank(bank_id=BANK, name="OpsLore test")
except Exception as e:
    print("create_bank note:", e)

client.retain(
    bank_id=BANK,
    content="Incident INC-1, payments-api latency. Fix: scaled replicas 4 to 8. Outcome: success. Conditions: traffic 3x, memory 60%.",
)
print("retained")
print(client.recall(bank_id=BANK, query="What fixed payments-api latency?"))