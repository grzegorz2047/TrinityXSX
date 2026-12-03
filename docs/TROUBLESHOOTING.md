# TrinityXSX goes back to the PS5 home screen

You start TrinityXSX and, instead of the game library, you land back on the PS5 home screen. This page shows you how to fix the most common causes and, if that doesn't help, how to collect the information we need to help you.

**You don't need any programming tools.** You only need:

- a Windows PC on the **same Wi-Fi or network** as your PS5;
- **FileZilla**, a free program for copying files between the PC and the PS5 (step 2 shows how to get it).

> **Did a notification say why?**
> Newer TrinityXSX versions show a notification on the PS5 when they can't start, and leave a file that explains the problem and what to do:
>
> ```
> /data/homebrew/PPSA83601/TRINITYXSX-PROBLEM.txt
> ```
>
> Copy it to your PC (step 2 shows how) and open it with Notepad. Its "What to try" list is usually all you need. If it doesn't help, send this file together with the logs (step 4).

---

## Step 1: Try the four most common fixes

Most of the time, one of these is the reason. No PC is needed for this step.

### 1. Load your jailbreak again after every restart

TrinityXSX needs **etaHEN**, **kstuff** and **elfldr** to be running **before** you open the TrinityXSX tile. A PS5 restart turns them all off.

After every restart:

1. Run your jailbreak again.
2. Wait until it says it is ready.
3. Only then open TrinityXSX.

### 2. Make sure elfldr uses port 9021

TrinityXSX sends a small helper program (Lapy) to **elfldr on port 9021** to get the access it needs. If elfldr isn't loaded, or uses another port, TrinityXSX goes straight back to the home screen.

### 3. Don't load a second Lapy

TrinityXSX brings its own Lapy helper. If you also load a separate "Lapy JB daemon" yourself, the two can conflict. Remove it from your autoload.

### 4. Install TrinityXSX in one way only

Pick **one** of these two ways. If you used both, remove one.

| Way | How |
| --- | --- |
| **ProsperoStore** (easiest) | Open ProsperoStore on the PS5, search for **TrinityXSX** (`PPSA83601`) and install it. |
| **`.ffpkg` image** | 1. Download `PPSA83601-vX.Y.Z.ffpkg.zip` from [Releases](https://github.com/grzegorz2047/TrinityXSX/releases).<br>2. **Unzip it on your PC.** Inside is a file named `PPSA83601.ffpkg`.<br>3. Copy **that file** (not the `.zip`) to `/mnt/ext1/PPSA83601.ffpkg` on the PS5. Step 2 below shows how to copy files.<br>4. Let ShadowMountPlus mount it. |

> **Common mistake:** copying the `.zip` to the PS5. The PS5 can't use it. Always unzip it on your PC first.

**Still going back to the home screen?** Continue with step 2.

---

## Step 2: Copy the log files to your PC

TrinityXSX writes down what it was doing when it stopped. These files tell us what went wrong.

### 2.1 Install FileZilla

1. Open **<https://filezilla-project.org>** on your PC.
2. Click **Download FileZilla Client**. Make sure it is the **Client**, not the Server.
3. Install it. If the installer offers extra software, **untick it**.

### 2.2 Find your PS5's address and FTP port

1. **Address:** on the PS5, go to **Settings → Network → Connection Status → View Connection Status** and write down the **IPv4 address**, for example `192.168.1.50`.
2. **Port:** your jailbreak starts an FTP server and usually shows its port in a notification when it loads. It is most often **`2121`**, and sometimes **`1337`**.

### 2.3 Connect

1. Open FileZilla.
2. In the bar at the top, fill in:

   | Field | What to type |
   | --- | --- |
   | **Host** | your PS5's address, for example `192.168.1.50` |
   | **Username** | leave empty |
   | **Password** | leave empty |
   | **Port** | `2121` (or the port your jailbreak showed) |

3. Click **Quickconnect**.

Now the **right** side of FileZilla shows the files on your **PS5**, and the **left** side shows your **PC**.

### 2.4 Download the logs

1. In the **Remote site:** box on the right, paste this and press **Enter**:

   ```
   /data/homebrew/PPSA83601
   ```

2. On the left side, open a folder on your PC, for example your **Desktop**.
3. Drag these from the **right** side to the **left** side:
   - `startup.log`
   - `wineserver-startup.log` (if you don't see it, that's fine)
   - `TRINITYXSX-PROBLEM.txt` (if it is there)
   - the whole **`logs`** folder
4. On your PC, select the files and the folder, right-click and choose **Send to → Compressed (zipped) folder**. Keep this zip for step 4.

> **The folder `/data/homebrew/PPSA83601` doesn't exist?**
> Then TrinityXSX couldn't even create its own folder, so there is no log yet. In FileZilla:
> 1. Go to `/data/homebrew`.
> 2. Right-click in the empty area → **Create directory** → type `PPSA83601`.
> 3. Start TrinityXSX on the PS5 once more.
> 4. Repeat this step (2.4).

---

## Step 3 (optional): See what went wrong yourself

On your PC, open **`startup.log`** with **Notepad** and scroll to the **very bottom**. The last few lines show where TrinityXSX stopped. Find the one that matches below:

| You see at the bottom | What it means | What to do |
| --- | --- | --- |
| The file is missing, or nothing from today | TrinityXSX didn't get far enough to write anything | Redo step 1 (especially **4. Install TrinityXSX in one way only**). |
| `data-mount ... detail=` followed by any number **except `110`** | TrinityXSX **couldn't get the access it needs** from Lapy. Lapy is tested only on some firmware versions and refuses on firmware it doesn't recognise | Check step 1, points **1–3**. If all of them are right, your firmware is probably not supported yet: send the logs (step 4). |
| `library-incomplete` | An earlier first start was interrupted, so TrinityXSX is only half-installed | See **Repair a half-finished install** below. |
| `storage-...-copy status=28` | The PS5's internal storage is **full** | Free up some space, then do **Repair a half-finished install** below. |
| `seed-repair-elevated status=1 ... detail=28` (not only at the bottom) | The PS5's internal storage became **full** while an update was copied | Free up at least 500 MB and start TrinityXSX again. Don't rename or delete anything. |
| `load-exec-returned` | The app's files are damaged | Download the release again and reinstall it (step 1, point 4). |

`data-mount ... detail=110` is the good case: the access worked.

### Repair a half-finished install

This makes TrinityXSX set itself up again from scratch. Nothing is deleted, so you can undo it.

1. In FileZilla, go to `/data/homebrew/PPSA83601`.
2. Rename these two folders (right-click → **Rename**):
   - `prefix` → `prefix-old`
   - `profiles` → `profiles-old`
3. Start TrinityXSX on the PS5. It copies fresh folders.
4. Once it works, you can bring your **saves** back. They are in `prefix-old/drive_c/users/prospero/`; copy what you need into the same place in the new `prefix` folder.
5. When everything works, you can delete `prefix-old` and `profiles-old` to free up space.

---

## Step 4: Ask for help

Open a [bug report on GitHub](https://github.com/grzegorz2047/TrinityXSX/issues/new?template=bug_report.yml) and include:

1. **The zip** from step 2.4.
2. **Your PS5 firmware version:** **Settings → System → System Software → Console Information**.
3. **The versions** of etaHEN, kstuff (full or "lite"), elfldr and ShadowMountPlus.
4. **Other payloads** you load at startup, for example PS5SXHelper.
5. **How you installed** TrinityXSX: ProsperoStore or the `.ffpkg` image.
6. **Which TrinityXSX version** you installed.

**Never upload game files, saves you don't want to share, or keys.** The logs contain none of these.

---

<details>
<summary><strong>For technical users: collect everything with one command</strong></summary>

If you have Python 3.12 or newer, this does all of step 2 and makes the zip for you:

```sh
python tools/collect_ps5_logs.py <PS5-IP> --port 2121
```

It collects only logs and `xcl.toml` settings (no game files or saves) into `trinityxsx-logs-*.zip`.

</details>
