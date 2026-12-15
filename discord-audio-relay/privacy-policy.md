# Discord Audio Relay Privacy Policy

Last updated: December 15, 2026

This policy covers the Discord Audio Relay bot ("the bot") and the relay software that controls it. It explains what Discord information the bot can see, what it does with that information, and what it never collects.

## How the bot works

The bot is controlled by the relay, a program that runs on the computer of the person operating it (the "operator"). The relay sends audio from the operator's computer into a Discord voice channel. There is no central server. The developer does not run any service that receives, stores or processes your information.

## What the bot can see

When the bot is in your server, Discord sends it the following, and the bot asks for nothing more:

- **Server information:** the server's name and ID, its channels, and its roles. The bot uses these to list the voice channels it can join and to check that it has permission to speak in them.
- **Voice channel activity:** who is in each voice channel. The relay shows the display names of people in each voice channel on the operator's control page, so the operator can see which call to join.

The bot does not ask Discord for the server member list, message content or presence, which are Discord's privileged intents.

## What the bot does not do

- It does not receive, listen to or record anyone's voice. It only sends audio.
- It does not read or store messages.
- It does not store user IDs, usernames, display names or any other information about the people in your server.
- It does not use analytics, tracking or advertising.
- It does not sell or share your information with anyone.

## What is stored, and where

Information from Discord is held only in the relay's memory while it is running, and is gone when the relay stops.

The relay saves one file, `config.json`, on the operator's own computer. It holds the bot's token and the operator's mixer settings: which audio sources are in the mix and how loud each one is. It holds no information about you or your server. It is never sent to the developer or anyone else.

## The control page

The operator controls the relay from a page in their web browser. By default only the operator's own computer can open that page. If the operator turns on network access, other devices on the same local network can also open it and see the same server, channel and display-name information listed above.

## Discord

Your use of Discord is covered by Discord's own [Privacy Policy](https://discord.com/privacy). Discord carries the bot's audio and messages between the bot and Discord's servers, and this policy does not cover what Discord does with information.

## Removing the bot

A server administrator can remove the bot at any time by kicking it from the server. Because the bot keeps no information about you or your server, there is nothing left to delete once it is gone. If you have a question about your information, contact us at the address below.

## Children

The bot is meant for people who meet Discord's minimum age requirement, and it knowingly collects no information from anyone.

## Changes to this policy

If this policy changes, the new version will be posted at this same address with a new "Last updated" date. Continuing to use the bot after a change means you accept the updated policy.

## Contact

Questions about this policy can be sent to samkaynor@gmail.com.
