"""Create (or update) the Billing & Insurance agent in Azure AI Foundry Agent Service.
The agent uses the project's 'chat' deployment and one function tool, get_invoice, which the
billing-insurance container executes through MCP with the caller's identity (no data lives in Foundry).
Prints the agent id -> pass it to infra/scripts/deploy-apps.sh. Auth: Entra ID (az login), no keys."""
import os
import sys
import time

from azure.ai.agents import AgentsClient
from azure.ai.agents.models import FunctionDefinition, FunctionToolDefinition
from azure.core.credentials import AccessToken

ENDPOINT = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
NAME = "citycare-billing-insurance"
INSTRUCTIONS = ("You are CityCare's billing assistant (synthetic training data). Call get_invoice with the invoice id, then "
                "explain the bill to the patient in plain, friendly language in at most 120 words. Use ONLY the invoice data and "
                "repeat every amount exactly as given in INR; group items (consultation, tests, medicines, bed stay); state total, "
                "amount paid and balance. Never invent charges, discounts or insurance outcomes. No medical advice.")
TOOL = FunctionToolDefinition(function=FunctionDefinition(
    name="get_invoice", description="Fetch an itemised invoice by id",
    parameters={"type": "object", "properties": {"invoice_id": {"type": "string"}}, "required": ["invoice_id"]}))


class StaticToken:  # token from `az account get-access-token --resource https://ai.azure.com`
    def get_token(self, *a, **k):
        return AccessToken(os.environ["FOUNDRY_TOKEN"], int(time.time()) + 3000)


def main():
    cl = AgentsClient(endpoint=ENDPOINT, credential=StaticToken())
    existing = next((a for a in cl.list_agents() if a.name == NAME), None)
    if existing:
        a = cl.update_agent(existing.id, model="chat", instructions=INSTRUCTIONS, tools=[TOOL])
    else:
        a = cl.create_agent(model="chat", name=NAME, instructions=INSTRUCTIONS, tools=[TOOL])
    print(a.id)


if __name__ == "__main__":
    sys.exit(main())
