# 💚 Doki Twitch Miner

**Earns Twitch drops for you and claims them automatically**, dressed up like
*Doki Doki Literature Club* — Monika edition.

Pick the campaigns you want, queue specific streamer drops, and let it watch in the
background (no video is downloaded). It can mine on several Twitch accounts at once.

![Mining page, Doki Doki theme](docs/screenshot-mining.png)

## Features

- **Every live drop campaign on Twitch**, in a searchable list with a progress bar for each drop.
- **Automatic claiming**: finished drops are claimed the moment they complete.
- **Drop queue**: pick exactly which drops to mine, in order. Drag to reorder, or right-click
  a drop to *Move to position* / *Swap with*. If the channels for the top drop are offline,
  the miner moves down the queue, and switches back as soon as a higher one comes online.
- **Games without drops yet**: add any game from a Twitch search, and it's mined as soon as a
  campaign for it starts (checked with every rescan, every 10 minutes by default).
- **Streamer drops first**: channel-specific drops (e.g. Rust's streamer drops) are mined
  before general drops. General drops keep progressing on streamer channels anyway.
- **Rust streamer and team drops** are read from [twitch.facepunch.com](https://twitch.facepunch.com/),
  so you can queue a streamer's drop even while they're offline. Team drops can be earned on
  any streamer in the team.
- **Multiple accounts at once**: tick "Mine" on as many accounts as you like. They share one
  campaign scan but keep their own progress and claims.
- **Auto-claim per account**: untick an account's **Claim** box to collect its finished drops
  yourself. They show as *Ready to claim* with a **Claim** button, while other accounts keep
  claiming automatically.
- **Picks up new campaigns by itself**: Twitch is rescanned regularly, and newly started
  campaigns for your games are mined automatically.
- **Two themes**: *Doki Doki* (pink polka dots) and *Just Monika* (her starry space room).
- **Runs in the tray**: minimize it and the window hides behind an icon by the clock while it keeps
  mining. Point at the icon to see the progress, click it to open the window, or right-click it to
  stop mining or quit. See [Running in the background](#running-in-the-background).
- **Optional start with Windows**, hidden in the tray, mining straight away.
- **Updates itself**: **Settings → Check for updates** installs the latest release in a few seconds.

![Campaigns page with the drop queue](docs/screenshot-campaigns.png)

## Download and run

1. Go to [**Releases**](../../releases) and download **`DokiTwitchMiner.exe`**.
2. Double-click it. Nothing to install.
   - The .exe isn't code-signed, so Windows SmartScreen may say *"Windows protected your PC"*:
     click **More info → Run anyway**.
   - Some antivirus programs flag PyInstaller apps by mistake. The full source is in this repo
     if you'd rather [run or build it yourself](#run-from-source).
3. On first launch it downloads its fonts (a few seconds). Until then it uses Windows fonts.

## Getting started

1. **Add account** (Mining page). Your browser opens `twitch.tv/activate`; confirm the code
   shown in the app. Repeat to add more accounts.
2. Open **Campaigns** and either
   - click **+ Queue** on the drops you want (the order is the mining order), or
   - tick **Mine game** to mine all of a game's campaigns, or
   - click **Add game...** on the **Games** tab to add any game, even one with no drops right now. It's
     mined as soon as one of its campaigns starts, so you won't miss it. Drops run on one specific game,
     so for a series pick the one that gets them (e.g. *Call of Duty: Warzone*, not *Call of Duty*,
     which on Twitch is the 2003 game). The search lists the most-watched games first.
3. Click **Start mining**. Progress bars fill up, and drops are claimed automatically.

Make sure each game's account is linked on
[twitch.tv/drops/campaigns](https://www.twitch.tv/drops/campaigns), or Twitch won't count any progress.

![Just Monika theme](docs/screenshot-just-monika.png)

## Running in the background

Minimize the window and it hides in the **tray** (the icons by the clock). Mining, claiming and rescans carry on.

- **Can't see the icon?** Windows 11 puts new ones behind the **^** arrow by the clock. Drag it onto the taskbar
  to keep it in view. Starting the miner again also opens the window.
- **Click** the icon to open the window. **Right-click** it to start or stop mining, or to quit.
- The window's **X** quits the miner. To make it hide in the tray instead, or to go back to minimizing to the
  taskbar, use the two tray options in **Settings → Startup and tray**.
- With **Start minimized when opened at Windows startup** ticked, it starts straight in the tray.

## Troubleshooting

| Problem | Fix |
|---|---|
| A red banner says watch time isn't reaching Twitch, or that drops are progressing slower | The banner names the cause and the fix (see [the table below](#connection-problems)). Click it to copy the details, e.g. to send to someone helping you. |
| A drop is stuck at the same percentage | Twitch isn't counting that campaign at the moment. After 8 minutes without progress the miner skips it (one campaign for an hour, or the whole game for 2 hours if the game account isn't linked), then tries again. |
| A campaign shows *Not progressing* | No progress for 8 minutes, usually because the game account isn't linked. Link it, then click **Refresh campaigns**. |
| It's mining games I didn't pick | That's the **Also mine games I haven't picked** option (Settings → Mining). Untick it and the miner only mines your queue and picked games, and waits when they have nothing left. |
| It says *Nothing to mine right now*, but a campaign for your game is running | Some general campaigns (e.g. Twitch Rivals events) are only listed on a few channels, though every drops-enabled stream of the game counts. Since v1.0.8 the miner watches any of those streams for them. Otherwise check that the game is picked or one of its drops is queued, then click **Refresh campaigns**. |
| A Rust drop is called *"... (team drop)"* or *"... (streamer drop)"* | It's listed on twitch.facepunch.com, but Twitch hasn't shown its campaign yet. Twitch never lists team drops on the team's channels, so the miner watches one of the team's live streamers. Within a few minutes the drop appears in your Twitch inventory and takes its real name. The name before that is guessed from the website, so it can differ slightly. If Twitch counts no watch time within 8 minutes, the drop is tried again an hour later. |
| Where are my settings? | `%APPDATA%\TwitchDropClaimer\` (settings, saved logins, downloaded fonts). |
| Something went wrong and I want to report it | Attach `%APPDATA%\TwitchDropClaimer\miner.log`. It records what the console showed, plus a health line every 5 minutes (memory, handles, cache size). It stays around 1 MB and contains no passwords or login tokens. |

### Connection problems

Twitch only counts watch time when the stream's video is requested from its video servers (`*.ttvnw.net`),
which the miner does every 20 seconds. A connection that's cut is retried once straight away. If requests
still fail for about a minute, the red banner says *watch time isn't reaching Twitch*. If only some fail
(a connection that drops now and then), it says *drops are progressing slower* and how many of the last 15
failed. Drops still progress then, just slower. Either way, the banner names one of these causes:

| The banner says | Fix |
|---|---|
| your DNS can't find Twitch's video servers | A DNS blocker (Pi-hole, AdGuard, NextDNS, router parental controls, a VPN's ad / tracker blocking) is blocking `*.ttvnw.net`. Allow-list it or turn the blocker off. |
| something is intercepting secure connections | Turn off your antivirus's "HTTPS scanning" / "web shield" (Avast, AVG, Kaspersky, ESET, Bitdefender) or add an exception for `DokiTwitchMiner.exe`. School and work networks can do this too. |
| a firewall or antivirus is blocking this app's internet access | Allow `DokiTwitchMiner.exe` in Windows Firewall and your antivirus. |
| the connection ... keeps getting cut | Usually a VPN, an antivirus "web shield" / HTTPS scanning, or unstable Wi-Fi. Try without the VPN, pause the web shield (or add an exception for `DokiTwitchMiner.exe`), restart the router or use Ethernet. |
| connections ... are timing out / being refused | Usually a VPN, proxy or firewall. Try without the VPN or on another network. |

A browser that still plays Twitch video doesn't rule out a DNS block: browsers often use their own "Secure DNS".
Quick checks in PowerShell: `Resolve-DnsName usher.ttvnw.net` (fails = DNS block) and
`Test-NetConnection usher.ttvnw.net -Port 443` (`TcpTestSucceeded : False` = firewall / VPN block).

## Updating

Open **Settings** and click **Check for updates** (top right). If there's a newer release, the miner shows
what's new. Say yes and it updates itself, with nothing to download or open on GitHub. It:

- downloads the new `DokiTwitchMiner.exe` from this repo's releases and checks it against the SHA-256
  checksum GitHub publishes for it,
- closes, puts the new version in place of the old one (same folder and name, so startup and shortcuts
  keep working) and opens again, mining again if it was mining.

Your settings, logins and drop queue are kept. If the old file can't be replaced (still in use, or antivirus
blocked it), the old version opens again and says so. If the miner sits in a folder Windows won't let it
write to (like `Program Files`), move it somewhere of your own, such as your Desktop.

**Running from source?** The same button updates the folder and reopens the miner (since v1.0.11). If the folder
is a Git checkout, it's fast-forwarded to the release with Git, which refuses if that would overwrite changes of
your own. Otherwise the release's files are copied over the old ones.

**Versions before v1.0.9** don't have the button: update those once by hand. Close the miner, download the new
`DokiTwitchMiner.exe` from [Releases](../../releases) and put it in place of the old file. Source folders older
than v1.0.11 also need updating by hand once (e.g. `git pull`).

## Uninstall

Open **Settings** and click **Uninstall...** (top right, under Updates). The miner then:

- signs itself out of your Twitch accounts, on Twitch's side too,
- removes itself from Windows startup and deletes its shortcuts,
- deletes its settings, saved logins, campaign list, log and fonts (`%APPDATA%\TwitchDropClaimer`),
- deletes `DokiTwitchMiner.exe` itself, a few seconds after it closes.

Your Twitch accounts, claimed drops and game items aren't affected. If you run it from source, your source
folder is left alone; delete it yourself.

To uninstall by hand instead: quit the miner, delete `DokiTwitchMiner.exe` and the `%APPDATA%\TwitchDropClaimer`
folder, and disconnect the miner under twitch.tv → **Settings → Connections**.

## Run from source

Needs **Python 3.10+** on Windows; only the standard library is used.

```powershell
python twitch_drop_claimer.py
```

`Start.bat` launches it without a console window, and `Create Shortcut.ps1` makes Desktop and
Start-menu shortcuts with the app icon.

### Build the .exe

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This creates `dist\DokiTwitchMiner.exe` with [PyInstaller](https://pyinstaller.org), in a
separate virtual environment.

## Notes

- **Use at your own risk.** Watching streams automatically isn't something Twitch officially
  allows, so there is some risk to your account, and more with several accounts from one PC.
- Not affiliated with, or endorsed by, **Twitch** or **Team Salvato**. *Doki Doki Literature
  Club* is © Team Salvato; this is an unofficial fan project.
- Fonts aren't bundled: [Riffic Free](https://www.dafont.com/riffic.font) (Inkyotter, free for
  personal use) and [Aller](https://www.fontsquirrel.com/fonts/aller) (Dalton Maag) are
  downloaded from their official pages on first launch, under their own licences.
- Monika illustration used with permission.
- Inspired by [DevilXD/TwitchDropsMiner](https://github.com/DevilXD/TwitchDropsMiner).
