"""Registro de drivers. "vendor" + "protocol" en config.json eligen el driver."""


def build_device(cfg, store):
    vendor = (cfg.get("vendor") or "").lower()
    proto = (cfg.get("protocol") or "").lower()
    if not cfg.get("host"):
        raise ValueError("falta 'host'")

    if vendor == "shure":
        from .shure import ShureDevice
        return ShureDevice(cfg, store)

    if vendor == "sennheiser":
        if proto in ("", "ssc", "ssc1", "sscv1"):
            from .sennheiser_ssc import SSCv1Device
            return SSCv1Device(cfg, store)
        if proto in ("ssc2", "sscv2"):
            from .sennheiser_ssc2 import SSCv2Device
            return SSCv2Device(cfg, store)
        if proto in ("g4", "ewg4", "mcp"):
            from .sennheiser_g4 import G4Device
            return G4Device(cfg, store)
        raise ValueError("protocolo Sennheiser desconocido: %s (ssc1, ssc2, g4)" % proto)

    if vendor in ("wisycom", "emberplus", "ember+"):
        from .wisycom_ember import EmberDevice
        return EmberDevice(cfg, store)

    raise ValueError("vendor desconocido: %s (shure, sennheiser, wisycom)" % vendor)
