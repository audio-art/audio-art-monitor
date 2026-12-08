# Plan: app "Audio Art Monitor"

Objetivo: que cualquier colega instale los tres monitores con un doble clic, sin Docker ni Terminal.

## Cómo será
- **App que se abre y se cierra.** Al abrirla arranca los 3 exportadores (Dante, RAVENNA, Wireless) + Prometheus + Grafana,
  todo incluido dentro de la app. Al cerrarla se para todo. No arranca sola al encender el ordenador.
- Abre los dashboards con la marca Audio Art en el navegador.
- Ventana / menú de control: abrir dashboards, estado de cada monitor, salir.
- Detección automática de adaptadores USB-Ethernet, como los lanzadores actuales.
- Contraseña de Grafana propia (no `admin/admin`) y sin rutas de ningún usuario concreto.

## Fases
1. **Mac** (Intel + Apple Silicon), probada en un MacBook Pro 2015 con Monterey.
2. **Instaladores automáticos** (.dmg) construidos con GitHub Actions en este repositorio.
3. **Windows** (.exe): detección de adaptadores multiplataforma; probar convivencia con Dante Controller/Bonjour y PTP.

## Notas
- Sin firma digital, macOS y Windows avisan al abrirla la primera vez; se abre igual (clic derecho → Abrir).
- Grafana (AGPL-3.0) y Prometheus (Apache-2.0) se pueden redistribuir con sus avisos de licencia.
- macOS ≥ 10.14 permite abrir puertos < 1024 (PTP 319/320) sin ser administrador.
