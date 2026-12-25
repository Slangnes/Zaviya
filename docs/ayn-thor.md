# AYN Thor: heat and power

With CPU and GPU both at full speed, the Thor (Snapdragon 8 Gen 2) makes more
heat than its case and fan get rid of, at any fan speed
([measured on a Thor under Android](https://github.com/lucker6/ayn-thor-gki)).
In release 1.5 the system slows only the GPU, from 85 °C on, and never the CPU.
Images built after 1.5 save power where a game doesn't need it, and slow the
CPU, too, when it gets hot. For release 1.5 there is a
[hotfix](#on-release-15).

> [!NOTE]
> The numbers below come from AYN's firmware, the kernel's description of the
> hardware and measurements made under Android. What the changes bring under
> Zaviya has not been measured on a Thor yet. [Reports](#measure-it) are welcome
> as a [GitHub issue](https://github.com/hashtagbasit/Zaviya/issues).

None of this applies to the Thor Lite, which has a different chip.

## What is different from 1.5

Silent, Balanced and Turbo are the performance profiles in Zaviya Control: open
Steam's Quick Access menu, then the plug icon.

| | Silent | Balanced | Turbo |
|---|---|---|---|
| Four middle CPU cores, at most | 1.79 GHz | 2.32 GHz | 2.80 GHz (all they have) |
| Fastest CPU core, at most | 1.84 GHz | 2.48 GHz | no limit |
| Heat limit above | 68 °C | 76 °C | 88 °C |
| Fan at 65 °C | 30 % | 45 % | 60 % |

- **60 Hz.** The top screen runs at 60 Hz, as in AYN's own system. Release 1.5
  runs it at 120 Hz. Two things are better at 120: a frame limit of 40, which
  stutters at 60 Hz, and frame generation at 2x, where the game itself gets only
  half of the screen's rate.
- **Frame limit.** A game renders at most as many frames as the screen shows,
  also while neither Steam nor the game sets a frame limit.
- **CPU limits.** The highest clocks cost the most. In the measurements above,
  the four middle cores take 41 % more power at 2.80 GHz than at 2.32 GHz, for
  16 % more work. The three small cores are not limited.
- **Heat limit.** While the CPU or the GPU stays above the temperature in the
  table, its highest clock goes down step by step: the CPU's to 1.5 GHz at the
  lowest, the GPU's to 401 MHz. The steps come back when the chip has cooled.
- **Fan.** Balanced and Turbo never blow less than the automatic mode of AYN's
  own system (20 % up to 45 °C, 45 % at 65 °C, 70 % at 85 °C). Silent does, to
  stay quiet.
- **Bottom screen.** "Turn off" cuts the panel's power. In 1.5 it only set its
  light to zero. A touch or the AYN button brings it back.

## Change it

| What | How |
|---|---|
| 120 Hz | Zaviya Control: "120 Hz screen" on, then restart the Thor |
| No frame limit, for fast-forward in emulators | Zaviya Control: "Hold games to the screen" off, then restart the Thor. Switch the frame limit off in Quick Access > Performance, too |
| No heat limit | In Konsole (Desktop Mode): `sudo nano /etc/konkrd.conf`, write `limit = no` under `[heat]` (1.5 has no such section: add both lines at the end), save, then `sudo systemctl restart konkrd`. Look again after an update: a full one replaces the file |
| Bottom screen off by itself in games | On the bottom screen: Settings > "Turn off in games", after 30 s, 2 min or 10 min without a touch |

`journalctl -b -u konkrd | grep heat:` in Konsole lists each step of the heat
limit since the Thor was started.

Three more things are your choice. The watts are estimates:

- **Playing plugged in.** Charging adds 1 to 2 W of heat in the same case. With
  "Bypass charging" in Zaviya Control the Thor runs from the charger and the
  battery stays at its level. Below 55 % it charges first.
- **Bottom screen.** Lit during a game, it takes 0.2 to 0.4 W.
- **Stick lights.** They are on by default. Off ("Stick lighting" in Zaviya
  Control) saves up to 0.2 W.

## On release 1.5

[`v1.5-thor-heat.sh`](../hotfixes/v1.5-thor-heat.sh) brings the fan curves, the
CPU limits, the heat limit, the bottom screen's changes and less background work
to an installed 1.5.

1. Download it on the Thor in Desktop Mode ("Download raw file" on its page).
2. Close the game, open Konsole and run

   ```bash
   bash ~/Downloads/v1.5-thor-heat.sh
   ```

3. Restart the Thor once.
4. 60 Hz and the frame limit need a new image. Until then, set them by hand: in
   a game, open Quick Access > Performance and set the refresh rate to 60 Hz and
   the frame limit to 60 or 30.

`bash ~/Downloads/v1.5-thor-heat.sh --status` lists which fixed files are
active. `--undo` in its place removes the hotfix; restart the Thor once after
that, too.

The hotfix does not change the released files of the system: at each start it
puts fixed copies in front of them. Official updates still install, and the next
one removes the hotfix, whether or not that update has these changes.

## Measure it

The same script can record temperatures, fan speed, battery power, clocks and
the busiest programs while you play. It works with and without the hotfix:

```bash
bash ~/Downloads/v1.5-thor-heat.sh --report
```

Start it in Konsole, go back to Game Mode and play. It records for 20 minutes
(`--report 40`: 40 minutes) and writes a text file to your home folder:
`thor-heat-before-….txt` without the hotfix, `thor-heat-after-….txt` with it.
Close the game before the time is up to have its average frame rate in the file.

To compare two reports, play the same part of the same game, unplugged, at the
same brightness and room temperature.

## In the code

- Profiles, fan and `HeatLimit`: `sm8650-overlay/usr/lib/konkr/konkrd`
- 60 Hz: `panel-modes` and `GAMESCOPE_MAX_REFRESH` in `gamescope-session`
- Frame limit: `limit_to_refresh` in gamescope
- Bottom screen's power: `BottomPanel` in
  `dualscreen-overlay/usr/lib/steamos-arm/bottom-screen/dashboard`
