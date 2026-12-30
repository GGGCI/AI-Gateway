"""建置 agentgateway 映像時用:依晶片下載官方執行檔並核對 SHA-256。"""
import hashlib
import os
import platform
import sys
import urllib.request

VERSION = "v1.8.1"
SHA = {"amd64": "69ed119d794b772eaeab84e7384043a8557c3b336c7a1988284ad682549bb191",
       "arm64": "c80655859647440468679f93644503860ac232016ebda57364db57cfc22c4a5e"}
arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
data = urllib.request.urlopen(f"https://github.com/agentgateway/agentgateway/releases/download/{VERSION}/agentgateway-linux-{arch}", timeout=300).read()
if hashlib.sha256(data).hexdigest() != SHA[arch]:
    sys.exit("agentgateway 的 SHA-256 不符,停止")
with open("/usr/local/bin/agentgateway", "wb") as f:
    f.write(data)
os.chmod("/usr/local/bin/agentgateway", 0o755)
