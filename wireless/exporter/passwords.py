"""
Llavero de contraseñas para equipos que las piden (EW-DX con firmware >= 4, SSC v2).

Pensado para equipos de alquiler: cada evento trae receptores con contraseñas distintas.
  * Se recuerda la contraseña de cada equipo por su número de serie (no por la IP, que cambia).
  * Todas las contraseñas que han funcionado alguna vez se prueban en los equipos nuevos,
    empezando por la última usada. Así, un equipo que ya vino en otro evento entra solo.
  * Si ninguna funciona, el equipo queda "pendiente de contraseña" y la app la pide.

Fichero JSON (en la carpeta de datos de la app, junto a wireless-config.json):
    {"known": ["última", "anterior", ...], "devices": {"<serie>": "contraseña"}}

Lo escriben dos procesos (el exportador al acertar una contraseña y la app al recibir una
nueva): se escribe de forma atómica y se relee cuando cambia.
"""
import json
import os
import threading
import time

MAX_KNOWN = 30          # contraseñas distintas que se prueban en un equipo nuevo


class Keyring(object):
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._mtime = None
        self._data = {"known": [], "devices": {}}

    # ------------------------------------------------------------ fichero
    def _load(self):
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            m = None
        if m == self._mtime:
            return
        self._mtime = m
        data = {"known": [], "devices": {}}
        if m is not None:
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
                data["known"] = [p for p in raw.get("known", []) if isinstance(p, str) and p]
                data["devices"] = {str(k): v for k, v in (raw.get("devices") or {}).items()
                                   if isinstance(v, str) and v}
            except (OSError, ValueError, AttributeError):
                pass
        self._data = data

    def _save(self):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = "%s.%d.tmp" % (self.path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=1, ensure_ascii=False)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        try:
            self._mtime = os.path.getmtime(self.path)
        except OSError:
            self._mtime = None

    # ------------------------------------------------------------ uso
    def stamp(self):
        """Cambia cada vez que alguien guarda una contraseña (para reintentar enseguida)."""
        with self._lock:
            self._load()
            return self._mtime

    def candidates(self, key, extra=()):
        """Contraseñas a probar en el equipo 'key', en orden: la suya, las del config, las conocidas."""
        with self._lock:
            self._load()
            out = []
            for p in [self._data["devices"].get(str(key))] + list(extra) + self._data["known"]:
                if p and p not in out:
                    out.append(p)
            return out

    def remember(self, key, password):
        """Guarda la contraseña de un equipo y la pone la primera de las conocidas."""
        if not password:
            return
        with self._lock:
            self._mtime = None
            self._load()
            changed = False
            if key and self._data["devices"].get(str(key)) != password:
                self._data["devices"][str(key)] = password
                changed = True
            known = self._data["known"]
            if not known or known[0] != password:
                self._data["known"] = ([password] + [p for p in known if p != password])[:MAX_KNOWN]
                changed = True
            if changed:
                self._save()

    def forget_all(self):
        with self._lock:
            self._data = {"known": [], "devices": {}}
            self._save()

    def count(self):
        with self._lock:
            self._load()
            return len(self._data["known"])


def wait_for_change(keyring, stop_event, timeout):
    """Espera hasta que se guarde una contraseña nueva, se pare el equipo o pase 'timeout' s."""
    if keyring is None:
        stop_event.wait(timeout)
        return
    t0, s0 = time.time(), keyring.stamp()
    while not stop_event.is_set() and time.time() - t0 < timeout:
        if keyring.stamp() != s0:
            return
        stop_event.wait(1.0)
