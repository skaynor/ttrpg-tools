/*
 * Sheet Export: a Roll20 Mod script that copies character sheets into a
 * GM-only handout, so that save-sheets.py (next to this file) can turn them
 * into files on your computer.
 *
 * Roll20 has no API that reaches a game's characters from outside it, and Mod
 * scripts cannot make network requests, so a handout is the way out.
 *
 * Install: in the game's settings, open Mod (API) Scripts, choose "New Script",
 * paste this file in and save. For the D&D 2024 sheet, set the Mod Script
 * Sandbox to 1.5 (the old "Experimental" server) on the same page, so the
 * values the sheet works out (max HP, AC, bonuses) can be read too.
 *
 * Use, as the GM, in chat:
 *   !sheet-export              every character a player controls
 *   !sheet-export --all        every character in the game
 *   !sheet-export --selected   the characters of the selected tokens
 *   !sheet-export Name, Name   characters by name
 */
/* global on, log, sendChat, playerIsGM, findObjs, getObj, createObj, Campaign, getComputed */

var SheetExport = SheetExport || (() => {
    'use strict';

    const VERSION = '1.0.0';
    const FORMAT = 'roll20-sheet-export/1';
    const COMMAND = '!sheet-export';
    const HANDOUT_NAME = 'Sheet Export';
    const HANDOUT_PATTERN = /^Sheet Export( \(\d+ of \d+\))?$/;

    // Exports bigger than this many characters of JSON are split over several
    // handouts, to stay well clear of whatever size Roll20 copes with.
    const PART_LIMIT = 1000000;
    // Reading a value the 2024 sheet works out can stall; give up on one after this.
    const COMPUTED_TIMEOUT_MS = 5000;
    const COMPUTED_AT_ONCE = 8;
    // ...and stop asking about one character's values after this long in all.
    const COMPUTED_BUDGET_MS = 60000;

    const TIMED_OUT = Symbol('timed out');
    let busy = false;

    const escapeHtml = (text) => String(text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');

    const toGm = (html) => sendChat('Sheet Export', `/w gm ${html}`, null, { noarchive: true });

    const withTimeout = (promise, ms) => Promise.race([
        promise,
        new Promise((resolve) => setTimeout(() => resolve(TIMED_OUT), ms)),
    ]);

    // Character bios and GM notes can only be read through a callback.
    const readText = (obj, field) => withTimeout(new Promise((resolve) => {
        try {
            obj.get(field, (value) => resolve(value === null || value === undefined || value === 'null' ? '' : value));
        } catch (err) {
            resolve('');
        }
    }), COMPUTED_TIMEOUT_MS).then((value) => (value === TIMED_OUT ? '' : value));

    const playerName = (id) => {
        if (id === 'all') {
            return 'All players';
        }
        const player = getObj('player', id);
        return player ? player.get('_displayname') : id;
    };

    const controllers = (character) => String(character.get('controlledby') || '')
        .split(',')
        .map((id) => id.trim())
        .filter(Boolean);

    // A character counts as a player character if anyone other than a GM controls it.
    const isPlayerCharacter = (character) => controllers(character)
        .some((id) => id === 'all' || !playerIsGM(id));

    // --- Reading one character ---------------------------------------------

    const computedNames = () => {
        let summary;
        try {
            summary = Campaign().computedSummary;
        } catch (err) {
            summary = null;
        }
        return summary && typeof summary === 'object' ? Object.keys(summary) : [];
    };

    // The 2024 sheet does not store derived values such as max HP, AC or skill
    // bonuses; it works them out when asked. Ask for every one it offers.
    const readComputed = async (characterId, names) => {
        if (typeof getComputed !== 'function' || !names.length) {
            return null;
        }
        const values = {};
        const failed = [];
        const deadline = Date.now() + COMPUTED_BUDGET_MS;
        let next = 0;
        const worker = async () => {
            while (next < names.length) {
                const name = names[next];
                next += 1;
                if (Date.now() > deadline) {
                    failed.push(name);
                    continue;
                }
                try {
                    const value = await withTimeout(
                        Promise.resolve(getComputed({ characterId, property: name })),
                        COMPUTED_TIMEOUT_MS,
                    );
                    if (value === TIMED_OUT) {
                        failed.push(name);
                    } else if (value !== undefined) {
                        values[name] = value;
                    }
                } catch (err) {
                    failed.push(name);
                }
            }
        };
        await Promise.all(Array.from({ length: COMPUTED_AT_ONCE }, worker));
        return { values, failed };
    };

    const readCharacter = async (character, names) => {
        const id = character.id;
        const attributes = findObjs({ _type: 'attribute', _characterid: id }).map((attr) => ({
            name: attr.get('name'),
            current: attr.get('current'),
            max: attr.get('max'),
        }));
        // The 2024 sheet keeps everything in one attribute called "store".
        const beacon = attributes.some((attr) => attr.name === 'store');
        const abilities = findObjs({ _type: 'ability', _characterid: id }).map((ability) => ({
            name: ability.get('name'),
            action: ability.get('action'),
            tokenAction: ability.get('istokenaction'),
        }));
        const [bio, gmNotes, computed] = await Promise.all([
            readText(character, 'bio'),
            readText(character, 'gmnotes'),
            beacon ? readComputed(id, names) : Promise.resolve(null),
        ]);
        return {
            id,
            name: character.get('name'),
            sheet: character.get('charactersheetname') || '',
            controlledBy: controllers(character).map(playerName),
            avatar: character.get('avatar') || '',
            bio,
            gmNotes,
            attributes,
            abilities,
            computed,
        };
    };

    // --- Writing the handouts ----------------------------------------------

    // The JSON is copied out of the handout as rendered text, so make it
    // survive that unchanged: one line, plain ASCII, and no runs of spaces
    // (which HTML would collapse). The escapes only ever land inside strings.
    const handoutSafeJson = (value) => JSON.stringify(value)
        .replace(/[\u007f-￿]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`)
        .replace(/ (?= )/g, '\\u0020');

    const splitIntoParts = (characters) => {
        const parts = [];
        let current = [];
        let size = 0;
        for (const character of characters) {
            const length = handoutSafeJson(character).length;
            if (current.length && size + length > PART_LIMIT) {
                parts.push(current);
                current = [];
                size = 0;
            }
            current.push(character);
            size += length;
        }
        if (current.length) {
            parts.push(current);
        }
        return parts;
    };

    const writeHandouts = (characters) => {
        const parts = splitIntoParts(characters);
        const exportedAt = new Date().toISOString();
        const names = parts.length === 1
            ? [HANDOUT_NAME]
            : parts.map((_, index) => `${HANDOUT_NAME} (${index + 1} of ${parts.length})`);

        // Clear out handouts left by an earlier export that had more parts.
        for (const old of findObjs({ _type: 'handout' })) {
            if (HANDOUT_PATTERN.test(old.get('name')) && !names.includes(old.get('name'))) {
                old.remove();
            }
        }

        return parts.map((part, index) => {
            const name = names[index];
            const handout = findObjs({ _type: 'handout', name })[0]
                || createObj('handout', { name, inplayerjournals: '', controlledby: '' });
            handout.set({ inplayerjournals: '', controlledby: '' });
            const document = {
                format: FORMAT,
                exporter: `Sheet Export ${VERSION}`,
                exportedAt,
                part: index + 1,
                parts: parts.length,
                characters: part,
            };
            // Notes cannot be set when a handout is created, only afterwards.
            handout.set('notes', [
                '<p>Copy all of this handout, then run save-sheets.py.</p>',
                `<pre>${escapeHtml(handoutSafeJson(document))}</pre>`,
            ].join(''));
            return handout;
        });
    };

    // --- Choosing characters -----------------------------------------------

    const chooseCharacters = (msg, args) => {
        const all = findObjs({ _type: 'character' });
        if (args.includes('--all')) {
            return { characters: all, missing: [] };
        }
        if (args.includes('--selected')) {
            const ids = (msg.selected || [])
                .map((sel) => getObj('graphic', sel._id))
                .filter(Boolean)
                .map((token) => token.get('represents'))
                .filter(Boolean);
            return { characters: all.filter((c) => ids.includes(c.id)), missing: [] };
        }
        const names = args.filter((arg) => !arg.startsWith('--')).join(' ')
            .split(',')
            .map((name) => name.trim())
            .filter(Boolean);
        if (names.length) {
            const wanted = names.map((name) => name.toLowerCase());
            const characters = all.filter((c) => wanted.includes(String(c.get('name')).trim().toLowerCase()));
            const found = characters.map((c) => String(c.get('name')).trim().toLowerCase());
            return { characters, missing: names.filter((name) => !found.includes(name.toLowerCase())) };
        }
        return { characters: all.filter(isPlayerCharacter), missing: [] };
    };

    const HELP = [
        '<b>Sheet Export</b> copies characters into a GM-only handout for save-sheets.py.',
        `<br><code>${COMMAND}</code> every character a player controls`,
        `<br><code>${COMMAND} --all</code> every character`,
        `<br><code>${COMMAND} --selected</code> the selected tokens' characters`,
        `<br><code>${COMMAND} Name, Name</code> characters by name`,
    ].join('');

    const run = async (msg, args) => {
        const { characters, missing } = chooseCharacters(msg, args);
        if (missing.length) {
            toGm(`No character is called ${missing.map((name) => `<b>${escapeHtml(name)}</b>`).join(', ')}.`);
        }
        if (!characters.length) {
            if (!missing.length) {
                toGm(`No characters to export. Try <code>${COMMAND} --all</code>.`);
            }
            return;
        }
        toGm(`Exporting ${characters.length} character${characters.length === 1 ? '' : 's'}...`);

        const names = computedNames();
        const exported = [];
        for (const character of characters) {
            exported.push(await readCharacter(character, names));
        }
        const handouts = writeHandouts(exported);

        const links = handouts
            .map((h) => `<a href="http://journal.roll20.net/handout/${h.id}">${escapeHtml(h.get('name'))}</a>`)
            .join(', ');
        const beacon = exported.filter((c) => c.attributes.some((a) => a.name === 'store'));
        const notes = [];
        if (beacon.length && !names.length) {
            notes.push('The values the 2024 sheet works out (max HP, AC, bonuses) were not read. '
                + 'Set the Mod Script Sandbox to 1.5 in the game settings to include them.');
        }
        const failed = beacon.reduce((sum, c) => sum + (c.computed ? c.computed.failed.length : 0), 0);
        if (failed) {
            notes.push(`${failed} worked-out values could not be read; the export still has everything stored on the sheets.`);
        }
        toGm(`Exported ${exported.map((c) => escapeHtml(c.name)).join(', ')} to ${links}. `
            + `Open ${handouts.length === 1 ? 'it' : 'each one'}, choose Edit, select all of the text, copy it, `
            + 'then run save-sheets.py.'
            + notes.map((note) => `<br>${escapeHtml(note)}`).join(''));
    };

    on('chat:message', (msg) => {
        if (msg.type !== 'api') {
            return;
        }
        const words = msg.content.trim().split(/\s+/);
        if (words[0] !== COMMAND) {
            return;
        }
        if (!playerIsGM(msg.playerid)) {
            return;
        }
        const args = words.slice(1);
        if (args.includes('--help')) {
            toGm(HELP);
            return;
        }
        if (busy) {
            toGm('An export is already running.');
            return;
        }
        busy = true;
        run(msg, args)
            .catch((err) => {
                log(`Sheet Export failed: ${err && err.stack ? err.stack : err}`);
                toGm(`The export failed: ${escapeHtml(err && err.message ? err.message : err)}`);
            })
            .then(() => {
                busy = false;
            });
    });

    on('ready', () => log(`Sheet Export ${VERSION} ready. Type ${COMMAND} in chat as the GM.`));

    return { VERSION };
})();
