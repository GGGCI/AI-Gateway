FROM python:3.12-slim-bookworm
COPY agentgateway/bin/agentgateway /usr/local/bin/agentgateway
CMD ["agentgateway", "-f", "/etc/agentgateway.yaml"]
