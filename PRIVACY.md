# Privacy policy: Beige Slicer and Print Lads

Last updated 2026-12-19.

Beige Slicer runs on your own PC. **Print Lads** is its optional Discord feature, which posts your printers' progress to a Discord channel you choose. This page covers both.

## The short version
- The developer receives **nothing**. There is no account, no server, no analytics and no tracking.
- Your printers talk to Beige over your own home network. That traffic never leaves your PC.
- Print Lads sends posts **directly from your PC to your Discord channel**. Nobody sits in between.

## What Print Lads does with Discord
When you press **Connect Discord**, Discord shows its own page where you pick a server and a channel and press Authorize. Beige asks for one permission only (`webhook.incoming`). Discord then creates a webhook for that one channel and gives it to Beige.

- Beige does **not** get your Discord login, your account name, your email, your friends or your servers' contents.
- The webhook address is saved only on your PC, in `%LOCALAPPDATA%\BeigeSlicer\discord.json`. It works like a password for that channel, so don't share that file.

## What gets posted
Only to the channel you picked, only while Print Lads is connected: a printer's name (or the nickname you gave it), the print's file name, the model's preview picture or a photo from the printer's camera, and the time, filament and goal when Beige knows them. Failed or cancelled prints are not posted. Once a message is in Discord, Discord's own [privacy policy](https://discord.com/privacy) applies to it.

## What stays on your PC
Printer addresses and access codes, your settings, print history, a print counter for milestones, and the webhook above. All of it lives in `%LOCALAPPDATA%\BeigeSlicer`.

## Taking it back
- Press **Disconnect** in Beige (Discord button, top right). Beige forgets the webhook.
- Or delete the webhook in Discord: Server Settings, Integrations, Webhooks. Posting stops at once.
- Or remove the app under Discord's User Settings, Authorized Apps.
- Uninstalling Beige removes the program. Delete `%LOCALAPPDATA%\BeigeSlicer` to remove the saved data.

## Children
Beige Slicer is not aimed at children and collects no personal information from anyone.

## Changes and contact
If this changes, the new version is posted here with a new date. Questions: open an issue at https://github.com/ladbeige/beige-slicer/issues
