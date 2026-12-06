# Setting up Telegram (beta)

On Telegram, Shephrd is **a bot** in **a group with topics**. Each agent gets its own topic. Shephrd connects out to Telegram by long polling, so nothing on your machine has to be reachable from the internet.

> [!NOTE]
> Telegram support is new. It passes the test suite against a fake Bot API, but has seen little real use. [Open an issue](https://github.com/Zezenta/Shephrd/issues) if something does not work.

Messages to a Telegram bot are **not end-to-end encrypted**: Telegram's servers can read your prompts and the agents' replies, as with any bot.

## What you need

- Linux with systemd, Python 3.10+, git and [Herdr](https://herdr.dev). No Node.js.
- A Telegram account.

## Steps

1. **Create the bot.** In Telegram, talk to [@BotFather](https://t.me/BotFather), send `/newbot`, choose a name and a username, and copy the token it gives you.
2. Run the installer:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Zezenta/Shephrd/master/install.sh | bash
   ```

   Or, in an existing install, `./onboard.py --platform telegram`.
3. Choose `telegram` and paste the token (it is hidden as you type). Setup checks it with Telegram and shows the bot's username.
4. **Create the group.** In Telegram:
   1. Create a new group.
   2. Turn on *Topics* in the group's settings.
   3. Add the bot and make it an **admin** with the **Manage topics** permission.
   4. From your own account, send `/shephrd` in the group.
5. Setup reads that message: it learns the group and that **you** are the owner. If topics are off or the bot cannot manage topics, it tells you; fix it and send `/shephrd` again. It waits up to 10 minutes.
6. Optional voice provider and the `/sh` question, as on WhatsApp.
7. Setup installs the dependencies and Herdr's integrations and starts `shephrd`.

Open an agent in Herdr inside a project folder, and its topic appears within seconds.

## Good to know

- Only one program may read a bot's messages at a time. Another Shephrd, or a script, using the same token makes Telegram answer *409 Conflict*, which the log reports. Give each machine its own bot.
- Messages in the group's *General* topic are ignored on purpose. Write in an agent's topic.
- Only your account gives orders. To allow someone else, add `tg:<their user id>` to `SHEPHRD_ALLOWED_SENDERS`.

## Where things are

| | |
|---|---|
| Settings | `~/.config/herdr/shephrd.env` (`SHEPHRD_TELEGRAM_*`) |
| Files received | `~/.cache/shephrd/media` |
| Service | `shephrd.service` (user unit) |
