"""管理员供应商配置、密钥掩码与路由热更新测试。"""
import copy
import io
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("ARK_API_KEY", "test-dummy-key")
os.environ.setdefault("BJMOMA_API_KEY", "test-dummy-key")
os.environ.pop("ADMIN_USER", None)
os.environ.pop("ADMIN_PASS", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from fastapi.testclient import TestClient
from app import config, provider_settings
from app.main import app

PASS, FAIL = [], []


def check(name, ok):
    (PASS if ok else FAIL).append(name)
    print(f"  {'✓' if ok else '✗'} {name}")


def main():
    old_env = {key: os.environ.get(key) for key in provider_settings.ENV_KEYS}
    old_routes = copy.deepcopy(config.ROUTES)
    with tempfile.TemporaryDirectory() as tmp:
        provider_settings.SETTINGS_PATH = Path(tmp) / "settings.json"
        client = TestClient(app)
        response = client.put("/api/admin/provider-settings", json={
            "env": {"ARK_API_KEY": "new-secret-key", "BJMOMA_BASE": "https://moma.example.com/v1",
                    "PUBLIC_BASE": "https://jojo.example.com"},
            "routes": {"image": {"provider": "ark", "model": "doubao-seedream-test"}},
        })
        check("保存供应商配置", response.status_code == 200)
        check("密钥仅返回掩码", response.json()["providers"]["ark"]["apiKeyMask"] == "••••-key"
              and "new-secret-key" not in json.dumps(response.json()))
        check("图片路由热更新为火山", config.ROUTES["image"]["provider"] == "ark"
              and config.ROUTES["image"]["model"] == "doubao-seedream-test")
        saved = json.loads(provider_settings.SETTINGS_PATH.read_text(encoding="utf-8"))
        check("配置在服务端持久化", saved["env"]["ARK_API_KEY"] == "new-secret-key"
              and saved["routes"]["image"]["provider"] == "ark")
        os.environ["ARK_API_KEY"] = "other-value"
        provider_settings.apply_saved()
        check("重启后恢复服务端配置", os.environ["ARK_API_KEY"] == "new-secret-key")
        public = client.get("/api/admin/provider-settings")
        check("读取接口不包含明文密钥", public.status_code == 200
              and "new-secret-key" not in public.text)
        invalid = client.put("/api/admin/provider-settings", json={
            "env": {"PUBLIC_BASE": "http://insecure.example.com"}, "routes": {},
        })
        check("非 HTTPS 地址被拒绝", invalid.status_code == 400)
        invalid_route = client.put("/api/admin/provider-settings", json={
            "env": {}, "routes": {"research": {"provider": "moma", "model": "unsupported"}},
        })
        check("不支持的能力路由被拒绝", invalid_route.status_code == 400)
        independent = client.put("/api/admin/provider-settings", json={
            "activeProvider": "moma",
            "profiles": {"moma": {"image": "moma-image-model"}, "ark": {"image": "ark-image-model"}},
            "env": {},
        })
        check("主生产链整体使用同一供应商", independent.status_code == 200
              and all(row["provider"] == "moma" for row in independent.json()["routes"]
                      if row["key"] in provider_settings.MAIN_ROUTE_KEYS))
        check("辅助能力独立使用火山", independent.json()["routes"][-2]["provider"] == "ark"
              and independent.json()["routes"][-1]["provider"] == "ark")
        check("另一家模型配置独立保留", independent.json()["profiles"]["ark"]["image"] == "ark-image-model")
        optional_aux = client.put("/api/admin/provider-settings", json={
            "activeProvider": "ark",
            "profiles": {"moma": {"research": "", "embedding": ""}}, "env": {},
        })
        check("MoMA 可选辅助能力允许留空", optional_aux.status_code == 200
              and optional_aux.json()["profiles"]["moma"]["research"] == ""
              and optional_aux.json()["profiles"]["moma"]["embedding"] == "")
        switched = client.put("/api/admin/provider-settings", json={"activeProvider": "ark", "profiles": {}, "env": {}})
        check("切回火山恢复独立模型且主链一致", switched.status_code == 200
              and switched.json()["profiles"]["ark"]["image"] == "ark-image-model"
              and all(row["provider"] == "ark" for row in switched.json()["routes"]
                      if row["key"] in provider_settings.MAIN_ROUTE_KEYS))
        original_catalog = provider_settings.catalog

        async def fake_catalog(provider):
            if provider == "moma":
                return {"count": 171, "message": "MoMA 目录正常"}
            raise ValueError("火山目录连接失败")

        provider_settings.catalog = fake_catalog
        try:
            validated = client.put("/api/admin/provider-settings", json={"validate": True, "env": {}})
            checks = validated.json()["catalogChecks"]
            check("保存后分别校验 MoMA 与火山", validated.status_code == 200
                  and checks["moma"]["ok"] is True and checks["moma"]["count"] == 171
                  and checks["ark"]["ok"] is False and checks["ark"]["message"] == "火山目录连接失败")
            check("目录校验不泄露密钥", "new-secret-key" not in validated.text)
        finally:
            provider_settings.catalog = original_catalog
        client.close()
        import gc
        gc.collect()
    for key, value in old_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    config.ROUTES.clear()
    config.ROUTES.update(old_routes)


if __name__ == "__main__":
    main()
    print(f"\n通过 {len(PASS)}/{len(PASS) + len(FAIL)}")
    sys.exit(1 if FAIL else 0)
