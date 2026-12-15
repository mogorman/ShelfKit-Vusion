# AX8052 / AX5043 radio configuration

The Europa tag and Galileo hub share the AX5043 PHY configuration in
`ShelfKit-Firmware/platform/ax8052/shared/axradio/config.c`. The current working fleet
build is symmetric **0x7E** (tag and hub transmit and match 0x7E).

Sources:

- `ShelfKit-Firmware/platform/ax8052/shared/axradio/config.c` — register writes and PHY/framing constants
- `ShelfKit-Firmware/jupiter/europa/sdcc-project.json` — tag preamble defines
- `ShelfKit-Firmware/probes/galileo/sdcc-project.json` — hub preamble defines

## Carrier / PLL

| Item | Value |
|---|---|
| Carrier | 868.300 MHz (`config.c:21`, channel word `0x21656A57`) |
| PLL VCO current | `PLLVCOI=0x99`, `PLLRNGCLK=0x04` |
| PLL loop / charge pump | `PLLLOOP=0x09`; `PLLCPI=0x02` full/TX, `0x01` RX |
| VCO divider | `PLLVCODIV=0x20` |
| Ranging | init `0x0A`, VCOI init `0x99`, calibration on |

## Modulation / TX

| Item | Value |
|---|---|
| Modulation | FSK (`MODULATION=0x08`) |
| Deviation | 25.0 kHz (`FSKDEV=0x003F04`; `FREQDEV` param sets = `0x0032`) |
| Bitrate | 100 kbit/s (`TXRATE=0x00FC10`) |
| Shaping | `MODCFGF=0x03`, `MODCFGA=0x05` |
| Encoding | `ENCODING=0x00`, PN9 off |
| TX power | 15 dBm (`TXPWRCOEFFB=0x0FFF`) |
| FEC | enabled (`FEC=0x13`: FEC on, `FECINPSHIFT=1`, `FECNEG=1`) |

## Preamble / sync

| Item | Value |
|---|---|
| TX preamble | `0x7E`, 112 bits (14 bytes), `preamble_flags=0x38`, no append bits/pattern |
| RX preamble match | `MATCH1PAT1/0=0x7E`; `MATCH1LEN=0x8A` (11 bits, raw mode); `MATCH1MAX=0x0A` |
| Sync word | 32 bits `CC AA CC AA` (`axradio_framing_syncword`, `synclen=32`) |
| Sync/match 0 | `MATCH0PAT = CC AA CC AA` |
| Sync flags | `0x38` |

The `0x7E` preamble is also the HDLC flag, which is why the AX5043 tag links
reliably on it.

## Framing / packet length / CRC

| Item | Value |
|---|---|
| Framing | `FRAMING=0x24` → `FRMMODE=HDLC` (2), `CRCMODE=CRC-16` (2) |
| CRC | hardware CRC-16; `axradio_framing_swcrclen=0` |
| Length config | `PKTLENCFG=0x80` (length at position 0, 8 bits), `PKTLENOFFSET=0x00` |
| Max length | `PKTMAXLEN=0xC8` = 200 bytes |
| FIFO chunk | `PKTCHUNKSIZE=0x0D` = 13 bytes |
| Address config | `PKTADDRCFG=0x01` → address position 1, LSB first, FEC sync search enabled, no CRC skip |
| MAC header | `maclen=4`, `addrlen=3`, destination at 1, no source, length at 0, `lenmask=0xFF`, `minpayloadlen=1` |

## TX/RX offsets

| Item | Value |
|---|---|
| TX deviation | 25 kHz (`FSKDEV=0x003F04`) |
| RX max RF offset (AFC) | `MAXRFOFFSET = 0x02BC6`; `FREQOFFSCORR=1` (correct at first LO); `axradio_phy_maxfreqoffset = 33618` Hz (~±33.6 kHz) |
| RX max data-rate offset | `MAXDROFFSET = 0` (bitrate tracking off) |
| RX baseband DC offset acquisition | `TMGRXOFFSACQ = 0x00` |
| RX AGC/preamble timings | `TMGRXBOOST=0x3E`, `TMGRXSETTLE=0x31`, `TMGRXCOARSEAGC=0x7F`, `TMGRXRSSI=0x03`, `TMGRXPREAMBLE2=0x17` |
| RSSI offset | `axradio_phy_rssioffset=64` |

## Current usage

- Europa tag and Galileo hub: both `SHELF_TX_PREAMBLE=0x7E`,
  `SHELF_RX_MATCH_PREAMBLE=0x7E`.
- This symmetric 0x7E AX8052 link has been verified end-to-end with an image
  transfer (tag reported `imgchk` matching the pushed frame).
- The CC1101 cannot receive 0x7E reliably; the AX8052 tag RX is reliable only
  with 0x7E. The CC1101 should use the asymmetric configuration (tag TX 0xAA,
  hub/CC1101 TX 0x7E) if it is used as the hub.
