#!/usr/bin/env python3
"""Ajusta el netaudio instalado en el entorno de build para que funcione dentro de la app.

netaudio 0.6 calcula al importar `Path(__file__).resolve().parents[5]` (la raíz de su repositorio,
solo para buscar compilaciones de desarrollo en target/). Dentro de la app empaquetada
(p. ej. C:\\AAM\\_internal\\netaudio\\core\\binding.pyc) no hay tantos niveles y la importación
falla con IndexError. Se cambia por una versión que no falla; si una versión futura ya no
tiene esa línea, no se toca nada.
"""
import importlib.util
import pathlib
import sys

OLD = "_REPO_ROOT = Path(__file__).resolve().parents[5]"
NEW = ("_REPO_ROOT = (lambda _p: _p.parents[5] if len(_p.parents) > 5 else _p.parent)"
       "(Path(__file__).resolve())  # parche Audio Art: app empaquetada")


def main():
    spec = importlib.util.find_spec("netaudio")
    if spec is None or not spec.submodule_search_locations:
        print("netaudio no instalado: nada que parchear")
        return 0
    base = pathlib.Path(list(spec.submodule_search_locations)[0])
    target = base / "core" / "binding.py"
    if not target.is_file():
        print(f"{target} no existe: nada que parchear")
        return 0
    src = target.read_text(encoding="utf-8")
    if NEW in src:
        print("netaudio ya parcheado")
    elif OLD in src:
        target.write_text(src.replace(OLD, NEW), encoding="utf-8")
        for pyc in (base / "core" / "__pycache__").glob("binding.*.pyc"):
            pyc.unlink()
        print(f"netaudio parcheado: {target}")
    else:
        print("netaudio sin la línea parents[5]: no hace falta parche")
    return 0


if __name__ == "__main__":
    sys.exit(main())
