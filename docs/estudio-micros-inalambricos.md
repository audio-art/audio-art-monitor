# Micros inalámbricos en el monitor (estudio, dic 2026)

Equipos: Shure Axient Digital (AD4D/AD4Q) · Sennheiser EW-DX · Wisycom MRK980

## Shure Axient Digital — Command Strings, TCP 2202
- Tiempo real con `SET METER_RATE <ms>` (100–65535 ms) → mensajes `SAMPLE`:
  `< SAMPLE ch ALL qual audBitmap audPeak audRms rfAntStats rfBitmapA rfRssiA rfBitmapB rfRssiB >`
  - qual 0–5 (255 = desconocido) · audio pico/RMS dBFS = v−120 · RSSI dBm = v−120 · antena X/R/B
  - Quadversity: antenas A–D
- Transmisor (GET/REP): TX_BATT_BARS, TX_BATT_CHARGE_PERCENT, TX_BATT_MINS (65533 aviso comunicación, 65534 calculando, 65535 desconocido),
  TX_BATT_HEALTH_PERCENT, TX_BATT_CYCLE_COUNT, TX_BATT_TEMP_C, TX_BATT_TYPE, TX_MODEL, TX_MUTE_MODE_STATUS, TX_LOCK, TX_POWER_LEVEL, TX_TALK_SWITCH
- Canal: CHAN_NAME, FREQUENCY, AUDIO_GAIN, AUDIO_MUTE, ENCRYPTION_STATUS, INTERFERENCE_STATUS, UNREGISTERED_TX_STATUS, FD_MODE
- Dispositivo: MODEL, DEVICE_ID, FW_VER, RF_BAND, TRANSMISSION_MODE, QUADVERSITY_MODE

### Qué aporta Wireless Workbench (documentación de WWB 7)
- No tiene API ni exportación de datos en vivo. El exportador va directo a los receptores (TCP 2202), independiente de WWB.
- Timeline: RF por antena, interferencia, nivel de audio, ShowLink 0–5, batería (barras o %), calidad de canal 0–5 → coincide con nuestro set de métricas.
- Event log: texto con fecha/hora en `Documents/Shure/Alerts` (Online, Offline, Status, Alert, Interference).
- Descubrimiento Shure: SLP multicast 239.255.254.253:8427 (no funciona dentro de Docker).
- Con el default gateway configurado, las command strings atraviesan subredes.
- Pendiente: probar que WWB y el exportador pueden estar conectados a la vez.

## Sennheiser EW-DX
### Firmware < 4 (EWDX2CH/2CHD/4CHD) — SSCv1: JSON/OSC, UDP 45, DNS-SD `_ssc._udp`
- Activar "3rd party access" (viene desactivado). Máx. 8 suscriptores.
- Medidores: `/m/rxN/rssi` (−107…0 dBm), `/m/rxN/rsqi` (0–100 %), `/m/rxN/divi` (0/A/B), `/m/rxN/af` (−138,5…0 dBFS)
- TX: `/mates/txN/battery/{gauge %, lifetime min, type}`, `type`, `name`, `mute`, `lock`, `capsule`, `trim`, `warnings` (sin TX → error 424)
- RX: `/rxN/{name,frequency,gain,mute,warnings}`, `/device/encryption`
### Firmware ≥ 4 (modelos "S": EWDX2CHS/2CHDS/4CHDS) — SSCv2: HTTPS REST, `_ssc-https._tcp`, 443, usuario/contraseña
Recursos (según el simulador incluido en WSM 4.9):
- `channel.N` {name, mute, mates, gain, outputLevel} · `channel.N.warnings`
- `channel.N.signalStrengthIndicator` · `channel.N.signalQualityIndicator` · `channel.N.diversityIndicator` · `channel.N.level`
- `transmitters.N` · `transmitters.N.battery` {type, lifetime, gauge} · `transmitters.N.warnings`
- `rf.channels.N` {frequency} · `rf.transmission` · `rf.encryption` · `device.state`
### Alternativa: WSM 4.9 como pasarela
WSM 4.9 (Mac) incluye el "Sennheiser Device API Host": REST `/api/devices`, `/api/channels` + WebSocket en el puerto 7171 (sin HTTPS ni OAuth). Pendiente de comprobar.

## Wisycom MRK980
- Sin protocolo documentado. Para terceros: **Ember+** (puerto 9000; activarlo en Wisycom Manager > Tools > Options > EMBER+ PROVIDER y en cada equipo).
- Árbol Ember+ no documentado → capturarlo con `wireless/tools/ember_dump.py` o EmberPlus Viewer.
- Datos del equipo (manual): RF A/B 10–70 dBµV o LQ, desviación de audio 5–150 %, batería TX, squelch, PTT, frecuencia/grupo/canal, nombre, alarmas.

## Pendiente con equipos reales
1. Firmware de los EW-DX (<4 → SSCv1, ≥4 → SSCv2)
2. Árbol Ember+ de un MRK980
3. Cadenas de ADTQ / P10T (IEM Shure)
4. Orden del bloque `/mm` del D6000
