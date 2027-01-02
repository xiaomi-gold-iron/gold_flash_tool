import json
import os.path
from binascii import hexlify


class HwParam:
    paramsetting = None
    hwcode = None
    appid = b""

    def __init__(self, config, meid: str, path: str = "logs"):
        self.config = config
        self.paramfile = "hwparam.json"
        self.config.hwparam_path = path
        self.appid = b""
        if isinstance(meid, bytearray) or isinstance(meid, bytes):
            meid = hexlify(meid).decode('utf-8')
        if meid is None:
            self.paramsetting = {}
        else:
            self.paramsetting = {}
            if os.path.exists(os.path.join(path, self.paramfile)):
                try:
                    tmp = json.loads(open(os.path.join(path, self.paramfile), "r").read())
                    if tmp["meid"] == meid:
                        self.paramsetting = tmp
                    else:
                        self.paramsetting = {}
                        self.paramsetting["meid"] = meid
                except Exception:
                    pass

    def loadsetting(self, key: str):
        if self.paramsetting is not None:
            if key in self.paramsetting:
                return self.paramsetting[key]
        return None

    def writesetting(self, key: str, value: str):
        if self.paramsetting is not None:
            self.paramsetting[key] = value
            self.write_json()

    def write_json(self):
        if self.paramsetting is not None:
            try:
                if self.config.hwparam_path and not os.path.exists(self.config.hwparam_path):
                    os.makedirs(self.config.hwparam_path, exist_ok=True)
                with open(os.path.join(self.config.hwparam_path, self.paramfile), "w", encoding="utf-8") as f:
                    f.write(json.dumps(self.paramsetting))
            except OSError:
                pass
