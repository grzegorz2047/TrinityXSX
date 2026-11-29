TrinityXSX goes back to the PS5 home screen: what to check

You don't need any programming tools for this. You need a Windows PC on the same network as your PS5 and one free program, FileZilla. It lets you look at and copy files on the PS5 from your PC.

Part 1: Quick checks (no PC needed)

Do these first. They fix the most common causes.

Reload your jailbreak after every PS5 restart. TrinityXSX needs etaHEN, kstuff and elfldr to be running before you open the TrinityXSX tile. After a reboot, run your jailbreak again, wait until it says it's ready, and only then start TrinityXSX.
elfldr must be listening on port 9021. TrinityXSX gets the rights it needs by sending a small program (Lapy) to elfldr on that port. If your elfldr uses a different port, or isn't loaded, TrinityXSX drops you back to the home screen.
Don't run a separate "Lapy JB daemon" yourself. TrinityXSX brings its own. Two at once can conflict.
Use only one install method:
Either ProsperoStore: install TrinityXSX (PPSA83601) from inside ProsperoStore on the PS5.
Or the .ffpkg image: the file you download from GitHub is a zip, named PPSA83601-vX.Y.Z.ffpkg.zip. Unzip it on your PC first. Inside is PPSA83601.ffpkg. Copy exactly that file to /mnt/ext1/PPSA83601.ffpkg (see Part 2 for how) and let ShadowMountPlus mount it. Do not copy the .zip itself.

If you tried both methods, pick one and remove the other.

If it still goes back to the home screen, continue with Part 2.

Part 2: Get the log files
A. Install FileZilla on your PC
Go to https://filezilla-project.org and click Download FileZilla Client (the Client, not the Server).
Install it. If the installer offers extra software, untick it.
B. Find your PS5's IP address and FTP port
On the PS5: Settings → Network → Connection Status → View Connection Status. Write down the IPv4 address, for example 192.168.1.50.
Your jailbreak runs an FTP server. When it loads, it usually shows its port in a notification, most often 2121 (some setups use 1337).
C. Connect
Open FileZilla. In the bar at the top fill in:
Host: your PS5's IP, for example 192.168.1.50
Username / Password: leave empty
Port: 2121 (or the port your jailbreak showed)
Click Quickconnect. The right-hand side now shows the PS5's files. The left-hand side is your PC.
D. Download the logs
In the Remote site: box on the right, type /data/homebrew/PPSA83601 and press Enter.
On the left, open a folder on your PC, for example your Desktop.
Drag these from right to left, so they copy to the PC:
startup.log
wineserver-startup.log (it may not exist; that's fine)
the whole logs folder
Put them in one zip on your PC: right-click → Send to → Compressed (zipped) folder.

If the folder /data/homebrew/PPSA83601 doesn't exist at all, TrinityXSX could not even create its own folder. Right-click inside /data/homebrew in FileZilla → Create directory → name it PPSA83601. Then start TrinityXSX once more, and repeat step D.

Part 3: Read the result yourself (optional)

Open startup.log in Notepad and scroll to the bottom. The last lines say where the start stopped:

What the last lines show	What it means	What to do
The file is missing, or has no line TrinityXSX storage-start from today	TrinityXSX never got far enough to write a log	Redo Part 1, step 4 (clean install, unzipped .ffpkg)
data-mount status=0 ... detail= followed by any number other than 110	TrinityXSX could not get the rights it needs (Lapy elevation failed). This is the most likely case on firmware 12.40, because the Lapy helper is only tested on 12.02 and refuses on firmware it doesn't recognise	Check Part 1, steps 1–3. If they're all fine, it's a firmware support issue: send the logs (Part 4)
library-incomplete	An earlier first start was interrupted, so the install is half-copied	In FileZilla, in /data/homebrew/PPSA83601, first download the prefix folder to your PC (it holds your saves). Then delete the prefix and profiles folders on the PS5 and start TrinityXSX again
storage-...-copy status=28	The PS5's internal storage is full	Free up space, then do the same as for library-incomplete
load-exec-returned	The app's files are damaged	Download the release again and reinstall
Part 4: Send these

Please send:

The zip from Part 2.
Your PS5 firmware (Settings → System → System Software → Console Information).
The exact versions of etaHEN, kstuff (full or "lite"), elfldr and ShadowMountPlus.
Whether you also load PS5SXHelper or any other payload at startup.
Which install method you used: ProsperoStore or the .ffpkg image.
Which TrinityXSX version you installed.
