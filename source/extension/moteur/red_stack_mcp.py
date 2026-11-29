"""Red Stack : serveur MCP (stdio) au-dessus de red_stack.py (créé le 2026-11-16).

Une session Claude Code pilote Red Stack comme l'utilisateur : état, détail d'un mod, propriétaire d'un fichier, profils,
bascule, options, priorités, réglages, retouches, plan. Aucune dépendance : JSON-RPC 2.0, un message par ligne.

  python -I red_stack_mcp.py --donnees X [--depot D --jeu J --magasin M | --sans-magasin]

RÈGLE : ce serveur n'écrit JAMAIS le jeu. Les outils changent le PROFIL (un fichier JSON) ; l'application au jeu passe par
`red_stack_demande_application`, qui dépose `demande.json` dans le dossier des données. L'extension VS Code la montre à
l'utilisateur (plan chiffré, Appliquer / Refuser) et lance elle-même `applique --go --si-plan <empreinte>` : ce qui est
appliqué est le plan que l'utilisateur a vu, ou rien. Sans l'extension, l'utilisateur lance la commande à la main.
"""
import argparse, datetime, json, os, subprocess, sys, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "red_stack.py")
LIMIT = 24000                                        # caractères rendus par outil, au plus

P_PROFIL = {"profil": {"type": "string", "description": "Profile name (default: actuel)"}}
P_ONOFF = {"valeur": {"type": "string", "enum": ["on", "off"]}}


def tool(name, desc, props=None, required=()):
    return {"name": name, "description": desc,
            "inputSchema": {"type": "object", "properties": props or {}, "required": list(required)}}


TOOLS = [
    tool("red_stack_etat",
         "State of the mods against a profile. Without a filter: counts per state and per stack, plus the mods that are "
         "not simply “posé” (installed). With a filter (stack, state, text of the name): the matching rows. States are "
         "stable codes in French: posé (installed), à poser (to install), à compléter (to complete), coupé (disabled), "
         "jamais posé (never installed), nouveau dans le dépôt (new in the repository), parqué (parked), nouveau (new "
         "arrival), retiré (removed).",
         {**P_PROFIL, "section": {"type": "string", "description": "Stack, e.g. 12_Weapons"},
          "etat": {"type": "string", "description": "Start of the state code: posé, coupé, à poser, parqué, nouveau, retiré…"},
          "texte": {"type": "string", "description": "Text contained in the zip name"},
          "nature": {"type": "string", "description": "What the zip installs: archive, xl, REDmod, scripts, tweaks, CET, RED4ext, asi, audio, ReShade, réglages "
                                                      "(settings), socle (core: a loader, or a mod that others cite)…"},
          "limite": {"type": "integer", "description": "Maximum number of rows (default 80)"}}),
    tool("red_stack_detail", "Entries of a zip: option, destination in the game, taken by the profile or not, state in the game (codes: lié = "
                             "linked, copié = copied, absent = missing, écrasé par… = overwritten by…, modifié en jeu = modified in game), "
                             "options of the pack, priorities.",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE active zip"}}, ["mod"]),
    tool("red_stack_fichier", "Which mod a game file belongs to (install registry): text contained in the path.",
         {"nom": {"type": "string"}}, ["nom"]),
    tool("red_stack_profils", "Lists the profiles; with `nom` and `source`, creates the profile `nom` by copying `source`.",
         {"nom": {"type": "string"}, "source": {"type": "string"}}),
    tool("red_stack_bascule", "Enables or disables a mod (text) or a whole stack IN THE PROFILE. Does not write the game.",
         {**P_PROFIL, "mod": {"type": "string"}, "section": {"type": "string"}, **P_ONOFF}, ["valeur"]),
    tool("red_stack_option", "Pick-and-choose pack: takes or leaves an options folder of a zip (`nom`) or a single one of its files "
                             "(`entree`), in the profile. Does not write the game. `mien` with `entree`: “this file belongs to this mod”, for "
                             "a game file present under an outside Red Stack pattern (on: the registry takes it when the plan is applied; "
                             "off: handed back).",
         {**P_PROFIL, "mod": {"type": "string"}, "nom": {"type": "string", "description": "Option; “direct” = the root"},
          "entree": {"type": "string", "description": "Path of a file INSIDE the zip, as red_stack_detail gives it"},
          "mien": {"type": "boolean"}, **P_ONOFF}, ["mod", "valeur"]),
    tool("red_stack_priorite", "Two mods deliver the same path with different contents: says which one wins, IN THE PROFILE. `gagnant` + "
                               "`perdant`: rule between the two mods. `gagnant` + `fichier`: this mod holds this single game file, whatever the "
                               "rule between mods. `annule`: forgets the rule.",
         {**P_PROFIL, "gagnant": {"type": "string"}, "perdant": {"type": "string"},
          "fichier": {"type": "string", "description": "Path of ONE file in the game, e.g. r6/scripts/x/y.reds"},
          "annule": {"type": "boolean"}}, ["gagnant"]),
    tool("red_stack_reglage", "Settings: patterns of files never linked to the store (kept as they are in the game). Without an argument: the "
                              "list. `ajoute` / `retire`: a pattern on the destination in the game.",
         {"ajoute": {"type": "string"}, "retire": {"type": "string"}}),
    tool("red_stack_retouches", "Files of a store tree that are no longer those of the zip (local edits). `annule` (with `mod`) puts the zip's "
                                "files back in the tree; the game only changes when the plan is applied.",
         {**P_PROFIL, "mod": {"type": "string"}, "annule": {"type": "boolean"}}),
    tool("red_stack_plan", "What would be installed, replaced, removed in the game for this profile. Writes nothing. Returns the counts, "
                           "the detail per zip, the conflicts, the files kept, and the fingerprint of the plan.", P_PROFIL),
    tool("red_stack_conflits", "Conflicts INSIDE the archives of the profile (read only). The game takes each resource from the first archive "
                               "loaded (byte order of the names, or modlist.txt): an archive wins over those loaded after it, loses to those "
                               "before; identical copies are counted apart. Without an argument: counts and pairs of archives. With `mod` or "
                               "`archive`: its resources, with wins over / loses to. With `ressources`: the reading per resource (taken from, "
                               "lost by, replaces the base game), which `texte` filters (path, archive or mod).",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE active zip"},
          "archive": {"type": "string", "description": "Name of a loaded archive"},
          "ressources": {"type": "boolean"}, "texte": {"type": "string"},
          "limite": {"type": "integer", "description": "Maximum number of pairs or resources returned (default 60)"}}),
    tool("red_stack_scripts", "CODE conflicts of the profile (read only): Redscript (competing @replaceMethod, duplicate @addMethod, "
                              "@wrapMethod that does not call wrappedMethod), TweakXL (same property with different values, removal against "
                              "addition, different lists, competing definitions) and literal SetFlat in code against another mod's tweak. "
                              "Levels: attention (to look at), revoir (to review), rien (compatible), info. The announced “last word” is "
                              "PREDICTED from the order of the file names, never observed in game. The first reading of a large profile takes "
                              "tens of seconds.",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE active zip: its findings only"},
          "niveau": {"type": "string", "enum": ["attention", "revoir", "rien", "info"], "description": "Default: attention and revoir"},
          "limite": {"type": "integer", "description": "Maximum number of findings returned (default 40)"}}),
    tool("red_stack_ordre", "Load order of the archives of archive/pc/mod, IN THE PROFILE (the game follows when the plan is applied). "
                            "Without an argument: the order, and whether modlist.txt is kept by the profile. `archive` + `avant` or `apres` "
                            "(another archive): proposes a name that goes before (it wins) or after, says who cites the archive by name, "
                            "writes nothing; with `voie` = modlist: notes in the profile the wanted order of modlist.txt. `archive` + "
                            "`renomme`: notes in the profile the name of the archive in the game (the zip does not change). `archive` + "
                            "`annule`: gives back the author's name. `annule` alone: stop keeping modlist.txt.",
         {**P_PROFIL, "archive": {"type": "string", "description": "Name of a loaded archive"},
          "avant": {"type": "string"}, "apres": {"type": "string"}, "voie": {"type": "string", "enum": ["nom", "modlist"]},
          "renomme": {"type": "string"}, "annule": {"type": "boolean"},
          "limite": {"type": "integer", "description": "Maximum number of order lines returned (default 80)"}}),
    tool("red_stack_noms", "Names IN THE GAME of what a mod installs (archives, .xl, files and folders of scripts and tweaks, CET folder, "
                           "REDmod folder), and who cites each one by name in the code of the repository (the mod itself included). With "
                           "`noms` = [{de: author's path, vers: new name}]: notes these names in the PROFILE (empty vers = author's name); "
                           "the zip does not change, the game follows when the plan is applied.",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE active zip"},
          "noms": {"type": "array", "items": {"type": "object", "properties": {"de": {"type": "string"}, "vers": {"type": "string"}},
                                              "required": ["de"]}}}, ["mod"]),
    tool("red_stack_fomod", "FOMOD installer of a zip (fomod/ModuleConfig.xml): its pages, its groups (key, type: single choice, several…), "
                            "its choices (taken or not, required, recommended), the pages ruled out by an earlier choice, and what it would "
                            "install. With `choix` = {group key: [names]}, `hors_jeu` (also install what goes outside the game folders) or "
                            "`libre` (ignore the installer, pick by hand): notes it in the PROFILE; the game follows when the plan is "
                            "applied.",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE active zip, or its exact key (stack/[folder/]name.zip)"},
          "choix": {"type": "object", "description": "{group key: [names of the choices]}", "additionalProperties": {"type": "array", "items": {"type": "string"}}},
          "hors_jeu": {"type": "boolean"}, "libre": {"type": "boolean"}}, ["mod"]),
    tool("red_stack_journal", "History of what Red Stack has WRITTEN, most recent first (read only): each application to the game (date, "
                              "profile, counts, and per mod: posé = installed, retiré = removed, mis à jour = updated from which version, "
                              "modifié = modified) and each action on the repository (parque = park, remonte = bring back, retire = move to the retired folder, supprime = retired zip deleted to the system recycle bin, renomme = rename, "
                              "convertit = convert, contenu = content, maj = update downloaded or filed, arrive = new mod received through a "
                              "link, reglages = settings backup or restore). Kept since version 0.10; the present state is read with "
                              "red_stack_etat.",
         {"mod": {"type": "string", "description": "Text contained in the name of a zip: its lines only"},
          "geste": {"type": "string", "enum": ["applique", "parque", "remonte", "pile", "retire", "supprime", "renomme", "convertit", "contenu", "maj", "arrive", "reglages"]},
          "depuis": {"type": "string", "description": "Date YYYY-MM-DD (time allowed: YYYY-MM-DDTHH:MM)"},
          "limite": {"type": "integer", "description": "Maximum number of entries returned (default 20)"}}),
    tool("red_stack_demande_application", "Asks the USER to apply the plan to the game. Does not apply it: files the request, which the user confirms or "
                                          "refuses in VS Code (Red Stack). Follow it with red_stack_suivi_demande.",
         {**P_PROFIL, "motif": {"type": "string", "description": "One sentence: why this change"}}),
    tool("red_stack_suivi_demande", "Where the last application request stands (codes): attente (waiting), appliquée (applied), refusée (refused), "
                                    "échec (failed)."),
    tool("red_stack_config", "Paths (repository, game, store, backups, reference), folder convention, outside Red Stack patterns, command run "
                             "before applying. Read only: the settings are changed in VS Code."),
    tool("red_stack_hors", "Outside Red Stack: patterns of game files left to a third-party installer (never linked, replaced or removed). "
                           "Without an argument: the list. `ajoute` / `retire`: a pattern; the effect comes when the plan is applied.",
         {"ajoute": {"type": "string"}, "retire": {"type": "string"}}),
    tool("red_stack_reference", "Checks the base game against the reference (copy of the clean game without its archives): files changed, gone, "
                                "replaced by a mod. Writes nothing; creating or restoring is done in VS Code."),
    tool("red_stack_magasin", "State of the store (one tree per mod, linked to the game) for this profile, read only: number of game files "
                              "linked or copied, size that Explorer adds up against real size on the disk, free room, trees without an active "
                              "mod (what a purge would free), local edits. The purge is done in VS Code.", P_PROFIL),
    tool("red_stack_prerequis", "Requirements of the mods (read only): what each mod needs, from three sources. `nexus` = the list the author "
                                "declares on the mod's Nexus page (no minimum version, and authors also list what they merely recommend: only "
                                "the free-text note tells, `optionnel` is a guess from that note). `fichiers` = a framework deduced from where "
                                "the zip puts its files (CET, RED4ext, redscript, TweakXL, ArchiveXL, Input Loader, Audioware, REDmod), known "
                                "without Nexus. `code` = read in the zip's scripts: a Redscript module imported, a global class or function "
                                "another zip declares, ModuleExists, a CET mod called by GetMod, a TweakXL record built ($base) on another "
                                "zip's record; `preuves` = file of the zip and line; a use always guarded (@if, ModuleExists, GetMod tested) "
                                "is a COMPATIBILITY (`compat` true, also `optionnel`): the mod uses the other one when present and works "
                                "without it, never counted as missing. `tenu_par` = the identity of the mod the user said holds this "
                                "requirement for every mod. `par` = the zips of the repository that provide it; `etat` (codes): actif = an active zip "
                                "provides it, dans le jeu = present in the game but not installed by Red Stack, coupé = its zip is disabled, "
                                "rangé = its zip is only parked or in an arrivals folder, absent = nowhere, externe = outside Nexus, not "
                                "checkable. Without `mod`: the frameworks, and the ACTIVE mods missing something (`manque` = frameworks, the mod "
                                "will not load; `a_voir` = declared mods not active). With `mod`: its full list and who requires it. `nexus` "
                                "true reads Nexus first for what is not cached yet (public API, no key).",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE active zip, or its exact key (stack/[folder/]name.zip)"},
          "nexus": {"type": "boolean", "description": "Read the declared requirements on Nexus first (only what is not cached)"},
          "requis": {"type": "string", "description": "With `ignore` or `tenu_par`: the `ident` of ONE requirement (as returned in a list)"},
          "ignore": {"type": "boolean", "description": "With `mod` (or `partout`) and `requis`: true = stop counting this requirement for this mod "
                                                       "(not needed, or held under another zip), false = count it again. Noted in the settings, "
                                                       "reversible; the game is not touched."},
          "partout": {"type": "boolean", "description": "With `ignore` and `requis`, without `mod`: the ignore applies to EVERY mod"},
          "tenu_par": {"type": "string", "description": "With `requis`: exact key of the zip that holds this requirement for every mod (a "
                                                        "re-upload under another Nexus number, a pack); \"-\" forgets it. Noted in the settings, reversible."}}),
    tool("red_stack_dependances", "Chain of requirements of ONE mod or framework (read only). `sens` chute (default): the ACTIVE mods that "
                                  "would no longer load if it went away, tier by tier (`palier` 1 = those requiring it, 2 = those requiring a "
                                  "tier-1 mod, and so on; a mod falls when ALL active providers of one of its firm requirements fell); "
                                  "`amputes` = mods that only lose an optional requirement. `sens` besoin: everything it needs, step by step. "
                                  "`noeuds` = {key: {palier, via, nom}}, `liens` = [{de, vers, requis, ferme, sources, preuve, raison}] "
                                  "(`preuve` = first file and line read in the code; `raison` of a link that is not firm: note = the "
                                  "author's note, ignore = ignored by the user). `compat` = compatibilities read in the code under a guard, "
                                  "OUTSIDE the chain (the mod works without them). `code` true reads the code of "
                                  "every zip not read yet first (half a minute to a minute the first time).",
         {**P_PROFIL, "mod": {"type": "string", "description": "Text that designates ONE zip, or its exact key (stack/[folder/]name.zip)"},
          "cadre": {"type": "string", "description": "Instead of `mod`: a framework code (cet, red4ext, redscript, tweakxl, archivexl, codeware, "
                                                     "input_loader, audioware, mod_settings, native_settings, redmod); `sens` chute only"},
          "sens": {"type": "string", "enum": ["chute", "besoin"], "description": "chute = what falls without it; besoin = what it needs"},
          "code": {"type": "boolean", "description": "Read the code of all zips not read yet first"}}),
    tool("red_stack_objets", "Items of the mods against a game save (read only, the save is never written): the weapons, clothing, "
                             "cyberware, weapon attachments (scopes, muzzles) and equipment mods (weapon, clothing and cyberware mods) "
                             "that the profile's TweakXL tweaks create, and for each one where the save holds it: `v` (on V), "
                             "`planque` (the stash), `garde_robe` (the wardrobe, which remembers clothing even once sold); `monte` = "
                             "installed on an item held there (a scope on a weapon). Without `partie`: the most recent save of the "
                             "saves folder. Mods with nothing owned come first. The kind of an item built on a game record is read in "
                             "the game's TweakDB (`tweakdb` true), else guessed from the record's name. Not seen: items created by a "
                             "RED-format .tweak file, by CET Lua or by Redscript; other records (internal weapon parts, programs, "
                             "recipes, blueprints, appearances, NPCs) are only counted (`non_classes`).",
         {**P_PROFIL, "partie": {"type": "string", "description": "Save to read: its folder name (e.g. ManualSave-183), or the path of its folder or sav.dat"},
          "mod": {"type": "string", "description": "Text that designates ONE active zip, or its exact key: its full list of items"},
          "sorte": {"type": "string", "enum": ["arme", "vetement", "implant", "accessoire", "module"],
                    "description": "Only this kind (weapon, clothing, cyberware, weapon attachment, equipment mod)"},
          "sans_objet_possede": {"type": "boolean", "description": "Only the mods of which no item is owned"},
          "limite": {"type": "integer", "description": "Mods returned at most (default 60)"}}),
    tool("red_stack_telemetrie", "Performance measurements, read if they are there (read only: Red Stack measures nothing and writes nothing to "
                                 "the game): Red Profiler captures (script time per mod), PresentMon CSV files (fps, CPU and GPU time) and "
                                 "Advanced Crash Reporter reports. `vue` mesures (default): one row per measurement, most recent first; `fps`, "
                                 "`ms` (frame time), `bas1` / `bas01` (1% and 0.1% low, in fps), `cpu` / `gpu` (ms per frame) come from "
                                 "PresentMon; `principal` (ms of scripts per frame on the main thread), `script` (all threads), `pics` "
                                 "(slow frames) and `pire` (worst frame, ms) from Red Profiler; `session` = the game launch it belongs to, "
                                 "when known. `vue` mods: the rows of ONE Red Profiler capture (`mesure`, default the most recent), heaviest "
                                 "first: `ms` = script time of the mod per frame on the main thread, `fil` = on other threads (never added "
                                 "to its cost), `pic` = its worst entry in a slow frame; with `mod`, the history of that mod capture by "
                                 "capture. `vue` plantages: crash and freeze reports with their verdict. MEASURED: these numbers, for the "
                                 "scene played and the mods installed at that moment. DEDUCED: `n_mods` and `config` (the history of Red "
                                 "Stack replayed backwards). NOT SAID: the cost of a mod made of archives or textures, or of a native "
                                 "plugin (it has no row: only the fps gap between two measurements of the same scene shows it); a missing "
                                 "row means “not seen”, not “free”.",
         {"vue": {"type": "string", "enum": ["mesures", "mods", "plantages"]},
          "source": {"type": "string", "enum": ["rp", "pm"], "description": "`vue` mesures: only Red Profiler (rp) or PresentMon (pm)"},
          "campagne": {"type": "string", "description": "`vue` mesures: only this PresentMon campaign (a subfolder of the folder set), as `campagnes` names it"},
          "mesure": {"type": "string", "description": "`vue` mods: `id` of a Red Profiler capture, as `vue` mesures gives it"},
          "mod": {"type": "string", "description": "`vue` mods: text contained in the zip key or in the name Red Profiler gives the mod"},
          "limite": {"type": "integer", "description": "Rows returned at most (default 40)"}}),
    tool("red_stack_sauvegardes", "Backups of the mods' settings: what the zips cannot give back (a setting delivered by a zip then changed, "
                                  "and any file a mod wrote while playing), plus the game's own settings outside its folder. Without an argument: the "
                                  "list. `cree`: makes one now (dated copy, the game is not touched; when nothing changed since the latest backup "
                                  "nothing is copied, `cree` is null and `identique` names that backup). `compare` (name of a backup, or “derniere” "
                                  "for the latest): what a restore would change in the game (`sans_mod`: files of a mod that is no longer in the "
                                  "game, never put back; `hors_jeu`: files outside the game folder); restoring is done in VS Code.",
         {"cree": {"type": "boolean"}, "compare": {"type": "string"}}),
    tool("red_stack_mises_a_jour", "Updates available on Nexus for the zips of the repository (read only, public API, no key): per zip, the version "
                                   "in place, the Nexus file that replaces it, the proposed name; the “à voir” (to check) cases (archived file, "
                                   "build for another game patch) with their reason; the mods ignored by the user. The files of each mod are kept "
                                   "for six hours (`frais` asks again). Downloading is done in VS Code: the user's API key is never given to the "
                                   "server.",
         {"frais": {"type": "boolean", "description": "Ask Nexus again for the files of all the mods"},
          "mod": {"type": "string", "description": "Text contained in the name of a zip: its lines only"},
          "ignore": {"type": "string", "enum": ["on", "off"], "description": "With `cle`: stop offering (on) or offer again (off) the updates of this mod; noted in the configuration, "
                                                                             "reversible"},
          "cle": {"type": "string", "description": "Exact key of the zip (stack/[folder/]name.zip), for `ignore`"}}),
    tool("red_stack_arrivages", "Arrivals of the repository (read only): zips of the arrivals folders, names in the Nexus app format, .7z / .rar "
                                "to convert. Per row: the status, the proposed name in the site's form, the candidates of a “doute” (to settle) "
                                "case, and `maj_de` when the arrival is the update of a zip in place. Reads the public Nexus API (six-hour "
                                "cache). Renaming, converting, filing, bringing back or parking WRITE the repository: in VS Code.",
         {"texte": {"type": "string", "description": "Text contained in the key of the arrival"}}),
    tool("red_stack_contenu", "Content of ONE zip against the naming convention of the repository (read only): proposed renames (de -> vers), "
                              "paths kept with their reason (hard-coded in another mod, load order…), notes. Rewriting the zip is done in VS "
                              "Code (“Content…”). The first reading of a large repository indexes the references (one minute).",
         {"cle": {"type": "string", "description": "Exact key of the zip (stack/[folder/]name.zip), as red_stack_etat or red_stack_arrivages gives it"},
          "nom": {"type": "string", "description": "Mod name to put in the files (default: taken from the zip name)"}}, ["cle"]),
]


class Erreur(Exception):
    pass


class Serveur:
    def __init__(self, a):
        self.base = []
        for k in ("depot", "jeu", "donnees", "magasin"):
            if getattr(a, k):
                self.base += ["--" + k, getattr(a, k)]
        if a.sans_magasin:
            self.base.append("--sans-magasin")
        self.data = os.path.abspath(a.donnees or os.path.join(HERE, "red_stack"))
        self.demande = os.path.join(self.data, "demande.json")

    def rs(self, *args):
        r = subprocess.run([sys.executable, "-I", TOOL, *args, *self.base, "--langue", "en", "--json"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        if r.returncode:
            raise Erreur((r.stderr or r.stdout).strip()[-2000:] or f"red_stack.py: code {r.returncode}")
        try:
            return json.loads(r.stdout)
        except ValueError:
            raise Erreur("Unreadable output from red_stack.py: " + r.stdout[:500])

    # ------------------------------------------------------------ outils

    def red_stack_etat(self, p):
        d = self.rs("etat", "--profil", p.get("profil") or "actuel")
        rows = d["mods"]
        filtre = any(p.get(k) for k in ("section", "etat", "texte", "nature"))
        if p.get("section"):
            rows = [r for r in rows if r["section"].lower() == p["section"].lower()]
        if p.get("etat"):
            rows = [r for r in rows if r["etat"].lower().startswith(p["etat"].lower())]
        if p.get("texte"):
            rows = [r for r in rows if p["texte"].lower() in r["cle"].lower()]
        if p.get("nature"):
            rows = [r for r in rows if p["nature"].lower() in [x.lower() for x in r.get("natures") or []]]
        compte, piles = {}, {}
        for r in d["mods"]:
            compte[r["etat"]] = compte.get(r["etat"], 0) + 1
            s = piles.setdefault(r["section"], {"zips": 0, "actifs": 0})
            s["zips"] += 1
            s["actifs"] += r["etat"].startswith(("posé", "à poser", "à compléter"))
        if not filtre:
            rows = [r for r in rows if r["etat"] != "posé" and not r["etat"].startswith(("parqué", "retiré", "nouveau ("))]
        n = int(p.get("limite") or 80)
        return {"compte": compte, "piles": piles, "lignes": len(rows), "notes": d["notes"], "conflits": d["conflits"],
                "anciennes_versions": d["anciennes"],
                "mods": [{k: r[k] for k in ("cle", "version", "etat", "taille", "fichiers_poses", "sel", "natures") if r.get(k) not in (None, "", [])}
                         for r in rows[:n]]}

    def red_stack_detail(self, p):
        return self.rs("detail", "--profil", p.get("profil") or "actuel", "--mod", p["mod"])

    def red_stack_fichier(self, p):
        return self.rs("fichier", "--nom", p["nom"])

    def red_stack_profils(self, p):
        if p.get("nom") or p.get("source"):
            if not (p.get("nom") and p.get("source")):
                raise Erreur("Creating a profile: `nom` AND `source`.")
            return self.rs("profils", "--profil", p["nom"], "--copie", p["source"])
        return self.rs("profils")

    def red_stack_bascule(self, p):
        if bool(p.get("mod")) == bool(p.get("section")):
            raise Erreur("bascule: `mod` OR `section`, not both.")
        cible = ["--mod", p["mod"]] if p.get("mod") else ["--section", p["section"]]
        d = self.rs("bascule", p["valeur"], "--profil", p.get("profil") or "actuel", *cible)
        return dict(d, suite="Profile changed, game unchanged: red_stack_plan to see, red_stack_demande_application to ask.")

    def red_stack_option(self, p):
        if not p.get("nom") and not p.get("entree"):
            raise Erreur("option: `nom` (an options folder) OR `entree` (a file of the zip).")
        cible = ["--entree", p["entree"]] if p.get("entree") else ["--nom", p["nom"]]
        if p.get("mien") and not p.get("entree"):
            raise Erreur("option: `mien` needs `entree` (the file of the zip that the mod claims).")
        return self.rs("option", p["valeur"], "--profil", p.get("profil") or "actuel", "--mod", p["mod"], *cible,
                       *(["--mien"] if p.get("mien") else []))

    def red_stack_priorite(self, p):
        if bool(p.get("perdant")) == bool(p.get("fichier")):
            raise Erreur("priorite: `perdant` (rule between two mods) OR `fichier` (a single game file), not both.")
        cible = ["--fichier", p["fichier"]] if p.get("fichier") else ["--perdant", p["perdant"]]
        return self.rs("priorite", "--profil", p.get("profil") or "actuel", "--gagnant", p["gagnant"], *cible,
                       *(["--annule"] if p.get("annule") else []))

    def red_stack_reglage(self, p):
        args = [x for k in ("ajoute", "retire") if p.get(k) for x in ("--" + k, p[k])]
        d = self.rs("reglage", *args)
        return d if args else {"utilisateur": d["utilisateur"], "defaut": d["defaut"]}

    def red_stack_retouches(self, p):
        args = ["--mod", p["mod"]] if p.get("mod") else []
        return self.rs("retouche", "--profil", p.get("profil") or "actuel", *args, *(["--annule"] if p.get("annule") else []))

    def red_stack_conflits(self, p):
        cible = ["--mod", p["mod"]] if p.get("mod") else ["--nom=" + p["archive"]] if p.get("archive") else []
        if p.get("ressources") and cible:
            raise Erreur("conflits: `ressources` is read over the whole profile; narrow it with `texte`, not with `mod` or `archive`.")
        d = self.rs("conflits", "--profil", p.get("profil") or "actuel", *(["--ressources"] if p.get("ressources") else cible))
        n = int(p.get("limite") or 60)
        o = d["ordre"]
        nom = lambda i: {"rang": i + 1, "archive": o[i]["archive"], "mod": o[i]["zip"] or "(outside Red Stack)"}
        tete = {k: d[k] for k in ("profil", "ordre_par", "compte", "illisibles")}
        if p.get("ressources"):                      # lecture par ressource : où le jeu la prend, qui la perd
            lib = lambda i: f"{o[i]['archive']} ({o[i]['zip'] or 'outside Red Stack'})"
            rows = [{"ressource": r["ressource"], "prise_dans": lib(r["prise_dans"]), "perdue_par": [lib(i) for i in r["perd"]],
                     **({"identique_dans": [lib(i) for i in r["identiques"]]} if r["identiques"] else {}),
                     **({"remplace_le_jeu_de_base": True} if r["base"] else {})} for r in d["ressources"]]
            if p.get("texte"):
                t = p["texte"].lower()
                rows = [r for r in rows if t in json.dumps(r, ensure_ascii=False).lower()]
            return {**tete, "en_conflit": d["total"], "copies_identiques_sans_conflit": len(d["identiques"]),
                    "trouvees": len(rows), "ressources": rows[:n]}
        if cible:
            return {**tete, "archives": [dict(nom(i), **{k: o[i][k] for k in ("ressources", "gagne", "perd", "identiques")}) for i in d["cible"]],
                    "total": d["total"],
                    "ressources": [{"ressource": r["ressource"], "archive": o[r["archive"]]["archive"],
                                    **{k: [o[i]["archive"] for i in r[k]] for k in ("gagne_sur", "perd_contre", "identique_a") if r[k]}}
                                   for r in d["ressources"][:n]]}
        paires = [r for r in d["paires"] if r["conflits"]]
        return {**tete, "paires_montrees": min(n, len(paires)),
                "paires": [{"gagnant": nom(r["gagnant"]), "perdant": nom(r["perdant"]), "ressources": r["conflits"],
                            "identiques": r["identiques"], "meme_mod": r["meme_mod"], "exemples": r["exemples"]} for r in paires[:n]]}

    def red_stack_scripts(self, p):
        d = self.rs("scripts", "--profil", p.get("profil") or "actuel", *(["--mod", p["mod"]] if p.get("mod") else []))
        veut = [p["niveau"]] if p.get("niveau") else ["attention", "revoir"]
        vues = [t for t in d["trouvailles"] if t["niveau"] in veut]
        n = int(p.get("limite") or 40)
        court = lambda t: {"niveau": t["niveau"], "voie": t["voie"], "sorte": t["sorte"], "cible": t["cible"],
                           **({"dernier_mot_prevu": t["lignes"][t["gagnant"]]["fichier"]} if t.get("gagnant") is not None else {}),
                           **({"raison": t["raison"]} if t.get("raison") else {}),
                           "lignes": [{"mod": l["prov"], "fichier": l["fichier"], "ligne": l["ligne"], "geste": l["geste"],
                                       **({"valeur": l["valeur"][:120]} if l["valeur"] else {})} for l in t["lignes"][:12]]}
        return {"profil": d["profil"], "lus": d["lus"], "compte": d["compte"], "sortes": d["sortes"], "limites": d["limites"][:20],
                "limites_total": len(d["limites"]), "trouvailles": [court(t) for t in vues[:n]], "total": len(vues)}

    def red_stack_objets(self, p):
        d = self.rs("objets", "--profil", p.get("profil") or "actuel", *(["--partie", p["partie"]] if p.get("partie") else []),
                    *(["--mod", p["mod"]] if p.get("mod") else []))
        so, n = p.get("sorte"), int(p.get("limite") or 60)
        mods = []
        for m in d["mods"]:
            objs = [o for o in m["objets"] if not so or o["sorte"] == so]
            possedes = sum(1 for o in objs if o["lieux"])
            if not objs or (p.get("sans_objet_possede") and possedes):
                continue
            mods.append({"mod": m["prov"], "possedes": possedes, "total": len(objs), "sortes": m["sortes"],
                         "objets": [{"rec": o["rec"], "sorte": o["sorte"], "lieux": o["lieux"], **({"monte": True} if o.get("monte") else {})}
                                    for o in objs[:200 if p.get("mod") else 30]]})
        partie = d["partie"] and {k: d["partie"].get(k) for k in ("nom", "chemin", "date", "niveau", "vie", "jeu")}
        return {"dossier": d["dossier"], "partie": partie, "erreur": d["erreur"], "parties": [x["nom"] for x in d["parties"][:30]],
                "possedes": d["possedes"], "objets": d["objets"], "non_classes": d["non_classes"], "limites": d["limites"][:20],
                "tweakdb": d.get("tweakdb"), "pieces_illisibles": d.get("pieces_illisibles"), "mods_total": len(mods), "mods": mods[:n]}

    def red_stack_telemetrie(self, p):
        d = self.rs("telemetrie")                    # sans --mesure : rien n'est écrit que le résumé gardé des mesures lues
        vue, n = p.get("vue") or "mesures", int(p.get("limite") or 40)
        if vue not in ("mesures", "mods", "plantages"):
            raise ValueError("`vue`: mesures, mods or plantages")
        tete = {"sources": d["sources"], "campagnes": d["campagnes"], "reste_a_lire": d["reste"]}
        plein = lambda o, cles: {k: o[k] for k in cles if o.get(k) not in (None, "", [])}
        if vue == "plantages":
            return {**tete, "total": len(d["plantages"]),
                    "plantages": [plein(r, ("date", "genre", "vie", "lancement", "verdict", "resume", "fichier", "la")) for r in d["plantages"][:n]]}
        session = {i: s["debut"] for s in d["sessions"] if s["connue"] for i in s["mesures"]}
        chiffres = ("id", "source", "debut", "duree", "images", "fps", "ms", "bas1", "bas01", "cpu", "gpu", "principal", "script", "pics", "pire",
                    "libelle", "campagne", "config", "n_mods")
        ligne = lambda m: {**plein(m, chiffres), **({"session": session[m["id"]]} if m["id"] in session else {}), "capture_presente": m["la"]}
        if vue == "mods":
            rp = [m for m in d["mesures"] if m["source"] == "rp"]
            cout = lambda r: {"mod": r["cle"] or None, "noms": r["noms"], **{k: round(r[k], 4) for k in ("ms", "fil", "appels", "pic")}, "pics": r["pics"]}
            if p.get("mod"):
                t = p["mod"].lower()
                hist = [{"mesure": m["id"], "debut": m["debut"], "fps": m["fps"], "n_mods": m["n_mods"], **cout(r)} for m in rp for r in m["mods"]
                        if t in (r["cle"] or "").lower() or any(t in x.lower() for x in r["noms"])]
                return {**tete, "captures": len(rp), "total": len(hist), "historique": hist[:n]}
            m = next((x for x in rp if x["id"] == p["mesure"]), None) if p.get("mesure") else (rp[0] if rp else None)
            if p.get("mesure") and m is None:
                raise ValueError("`mesure`: the id of a Red Profiler capture, as `vue` mesures gives it: " + p["mesure"])
            if m is None:
                return {**tete, "mesure": None, "mods": []}
            rangs = sorted(m["mods"], key=lambda r: -r["ms"])
            return {**tete, "mesure": ligne(m), "mods_total": len(rangs), "mods": [cout(r) for r in rangs[:n]]}
        rangs = [m for m in d["mesures"] if (not p.get("source") or m["source"] == p["source"])
                 and (not p.get("campagne") or m["campagne"].lower() == p["campagne"].lower())]
        return {**tete, "total": len(rangs), "mesures": [ligne(m) for m in rangs[:n]]}

    def red_stack_ordre(self, p):
        args = ["--nom=" + p["archive"]] if p.get("archive") else []
        for k in ("avant", "apres", "renomme"):
            if p.get(k):
                args.append(f"--{k}={p[k]}")
        if p.get("voie"):
            args += ["--voie", p["voie"]]
        if p.get("annule"):
            args += ["--annule"] + ([] if p.get("archive") else ["--modlist"])
        d = self.rs("ordre", "--profil", p.get("profil") or "actuel", *args)
        tete = {"profil": d["profil"], "ordre_par": d["ordre_par"], "archives": len(d["ordre"]),
                "modlist": dict(d["modlist"], lignes=len(d["modlist"]["lignes"]))}
        if d["propose"] or d["fait"]:
            return {**tete, "propose": d["propose"], "fait": d["fait"],
                    "suite": "nothing written" if d["propose"] else "noted in the profile; the game follows when the plan is applied (red_stack_plan)"}
        n = int(p.get("limite") or 80)
        return {**tete, "ordre": [f"{o['rang']} {o['archive']}" + (f" (auteur : {o['origine']})" if o["renommee"] else "")
                                  + ("" if o["zip"] else " [outside Red Stack]") for o in d["ordre"][:n]]}

    def red_stack_noms(self, p):
        args = ["--fixe", json.dumps(p["noms"], ensure_ascii=False)] if p.get("noms") else []
        d = self.rs("noms", "--profil", p.get("profil") or "actuel", "--mod", p["mod"], *args)
        court = lambda cites: sorted({c["zip"] + ("  (the mod itself)" if c["soi"] else "") for c in cites})
        out = {"profil": d["profil"], "mod": d["cle"], "actif": d["actif"],
               "noms": [{"genre": u["genre"], "auteur": u["chemin"], "dans_le_jeu": u["actuel"], "renomme": u["renommee"],
                         **({"cite_par": court(u["cites"])} if u["cites"] else {}), **({"note": u["note"]} if u["note"] else {})}
                        for u in d["unites"]]}
        if d["fait"]:
            out["fait"] = [{"de": f["de"], "vers": f["vers"], **({"a_relire": court(f["cites"])} if f["cites"] else {})} for f in d["fait"]]
            out["suite"] = "noted in the profile; the game follows when the plan is applied (red_stack_plan)"
        return out

    def red_stack_fomod(self, p):
        neuf = {k: p[k] for k in ("choix", "hors_jeu", "libre") if k in p}
        cible = ["--cle", p["mod"]] if p["mod"].lower().endswith(".zip") and "/" in p["mod"] else ["--mod", p["mod"]]
        d = self.rs("fomod", "--profil", p.get("profil") or "actuel", *cible, *(["--fixe", json.dumps(neuf, ensure_ascii=False)] if neuf else []))
        if d.get("fomod") is False:
            return d
        for pg in d["pages"]:
            for g in pg["groupes"]:
                g["plugins"] = [{"nom": x["nom"], "choisi": x["choisi"], **({"usage": x["usage"]} if x["usage"] != "Optional" else {}),
                                 **({"description": x["desc"][:300]} if x["desc"] else {})} for x in g["plugins"]]
        d["fichiers_total"], d["fichiers"] = len(d["fichiers"]), [f"{f['dest']}  <-  {f['entree']}" for f in d["fichiers"][:60]]
        if d.get("fait"):
            d["suite"] = "noted in the profile; the game follows when the plan is applied (red_stack_plan)"
        return d

    def red_stack_journal(self, p):
        args = [x for k in ("mod", "geste", "depuis") if p.get(k) for x in ("--" + k, str(p[k]))]
        d = self.rs("journal", "--limite", str(int(p.get("limite") or 20)), *args)
        for e in d["entrees"]:                       # une grosse application : quarante mods, le reste compté
            if len(e.get("mods", [])) > 40:
                e["mods_total"], e["mods"] = len(e["mods"]), e["mods"][:40]
        return d

    def plan(self, profil):
        d = self.rs("plan", "--profil", profil)
        par_zip = {}
        for k in ("pose", "remplace", "retire", "lie", "delie"):
            for r in d[k]:
                par_zip.setdefault(r["zip"], {}).setdefault(k, 0)
                par_zip[r["zip"]][k] += 1
        return d, {"profil": profil, "compte": d["compte"], "empreinte": d["empreinte"], "vrai_jeu": d["reel"],
                   "jeu_lance": d["jeu_lance"], "deja_en_place": d["ok"], "par_zip": par_zip, "conflits": d["conflit"],
                   "gardes_modifies_en_jeu": [f"{r['dest']} ({r.get('raison', '')})" for r in d["garde_modifie"][:60]],
                   "presents_non_poses_par_l_outil": [r["dest"] for r in d["inconnu"][:60]], "notes": d["notes"],
                   "mods_coupes": d.get("coupes", []), "actifs_sans_un_prerequis": d.get("prerequis", []),
                   "lies_repris_d_un_autre_mod": [f"{r['dest']} ({r['ancien']} -> {r['zip']})" for r in d["lie"] if r.get("ancien")][:60]}

    def red_stack_plan(self, p):
        return self.plan(p.get("profil") or "actuel")[1]

    def red_stack_demande_application(self, p):
        d, resume = self.plan(p.get("profil") or "actuel")
        ecrit = sum(d["compte"][k] for k in ("pose", "remplace", "retire", "lie", "delie", "pris", "rendu", "modlist"))
        if not ecrit:
            return {"demande": None, "message": "Nothing to write in the game for this profile: no request filed.", **resume}
        if d["compte"]["conflit"]:
            raise Erreur(f"{d['compte']['conflit']} conflict(s) to settle first (red_stack_priorite): "
                         + " ; ".join(c["dest"] + " <- " + " | ".join(c["zips"]) for c in d["conflit"][:10]))
        dem = {"id": uuid.uuid4().hex[:12], "date": datetime.datetime.now().isoformat(timespec="seconds"), "etat": "attente",
               "profil": resume["profil"], "empreinte": d["empreinte"], "compte": d["compte"], "par_zip": resume["par_zip"],
               "motif": (p.get("motif") or "")[:400], "vrai_jeu": d["reel"]}
        os.makedirs(self.data, exist_ok=True)
        tmp = self.demande + ".tmp"
        json.dump(dem, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, self.demande)
        return {"demande": dem["id"], "etat": "attente", "jeu_lance": d["jeu_lance"],
                "message": "Request filed. The user confirms or refuses it in VS Code (Red Stack). Nothing is written until then: do not "
                           "try to apply it any other way. Follow-up: red_stack_suivi_demande."
                           + (" The game is running: they will have to close it first." if d["jeu_lance"] else ""),
                "a_la_main": f"python -I red_stack.py applique --profil {resume['profil']} --go --vrai-jeu --si-plan {d['empreinte']}",
                "compte": d["compte"], "par_zip": resume["par_zip"]}

    def red_stack_suivi_demande(self, p):
        if not os.path.isfile(self.demande):
            return {"demande": None, "message": "No request."}
        return json.load(open(self.demande, encoding="utf-8"))

    def red_stack_config(self, p):
        c = self.rs("config")
        for k in ("reglages", "reglages_defaut", "convention_defaut"):
            c.pop(k, None)
        return {**c, "arguments_du_serveur": self.base}

    def red_stack_hors(self, p):
        return self.rs("hors", *[x for k in ("ajoute", "retire") if p.get(k) for x in ("--" + k, p[k])])

    def red_stack_reference(self, p):
        d = self.rs("reference")                     # contrôle seul : créer ou restaurer reste un geste de l'utilisateur
        for k in ("modifies", "manquants", "par_mod"):
            d[k + "_total"], d[k] = len(d[k]), d[k][:60]
        return d

    def red_stack_magasin(self, p):
        d = self.rs("magasin", "--profil", p.get("profil") or "actuel")
        d["sans_mod_total"], d["sans_mod"] = len(d["sans_mod"]), d["sans_mod"][:60]
        d["retouches_total"], d["retouches"] = len(d["retouches"]), d["retouches"][:60]
        return d

    def red_stack_prerequis(self, p):
        if p.get("requis") and p.get("tenu_par"):   # tenu par un autre zip, pour tous les mods (ou oublié par « - »)
            off = p["tenu_par"] == "-"
            self.rs("prerequis", "off" if off else "on", "--profil", p.get("profil") or "actuel", "--requis", p["requis"], "--tenu-par", p["tenu_par"])
        elif p.get("requis") and "ignore" in p:     # ne plus compter, ou compter de nouveau, UN prérequis de ce mod (ou de tous)
            if p.get("partout"):
                self.rs("prerequis", "on" if p["ignore"] else "off", "--profil", p.get("profil") or "actuel", "--partout", "--ignore", "--requis", p["requis"])
            elif not p.get("mod"):
                raise ValueError("`requis` and `ignore` need `mod` or `partout`")
            else:
                cle = self.rs("prerequis", "--profil", p.get("profil") or "actuel", "--mod", p["mod"])["mods"][0]["cle"]
                self.rs("prerequis", "on" if p["ignore"] else "off", "--profil", p.get("profil") or "actuel", "--cle", cle, "--ignore", "--requis", p["requis"])
        d = self.rs("prerequis", "--profil", p.get("profil") or "actuel", *(["--mod", p["mod"]] if p.get("mod") else []),
                    *(["--nexus"] if p.get("nexus") else []))
        if p.get("mod"):                             # un mod : sa liste entière, et qui l'exige (soixante noms, le reste compté)
            r = d["mods"][0]
            r["requis_par_total"], r["requis_par"] = len(r["requis_par"]), r["requis_par"][:60]
            return {"mod": r, "erreur": d["erreur"]}
        absents = lambda r: [{k: e[k] for k in ("nom", "cadre", "mod", "etat", "notes", "par")}
                             for e in r["requis"] if e["etat"] in ("coupé", "rangé", "absent") and not e["optionnel"] and not e["ignore"]]
        vus = [{"cle": r["cle"], "manque": r["manque"], "a_voir": r["a_voir"], "absents": absents(r)} for r in d["mods"] if r["manque"] or r["a_voir"]]
        for c in d["cadres"]:
            c["par"] = c["par"][:5]
        return {"cadres": d["cadres"], "lus_sur_nexus": d["compte"], "mods_sans_un_cadre": d["manques"], "mods_a_voir": d["a_voir"],
                "optionnels_absents": d["optionnels"], "mods": vus[:80], "mods_total": len(vus), "erreur": d["erreur"]}

    def red_stack_dependances(self, p):
        if bool(p.get("mod")) == bool(p.get("cadre")):
            raise ValueError("one of `mod` or `cadre`")
        besoin = p.get("sens") == "besoin"
        d = self.rs("prerequis", "--profil", p.get("profil") or "actuel", *(["--mod", p["mod"]] if p.get("mod") else ["--cadre", p["cadre"]]),
                    "--besoin" if besoin else "--chute", *(["--code"] if p.get("code") else []))
        noeuds = d["noeuds"]
        if len(noeuds) > 400:                        # une chaîne énorme (CET) : les 400 premiers par palier, le reste compté
            garde = dict(sorted(noeuds.items(), key=lambda i: i[1]["palier"])[:400])
            d["noeuds_total"], d["noeuds"] = len(noeuds), garde
            d["liens"] = [l for l in d["liens"] if l["de"] in garde and l["vers"] in garde]
            d["compat"] = [c for c in d.get("compat", []) if c["vers"] in garde]
        return d

    def red_stack_sauvegardes(self, p):
        if p.get("cree"):                            # `cree` nul : rien n'a changé depuis `identique`, aucune copie de plus
            d = self.rs("sauvegarde", "--cree")
            return {"cree": d["cree"], "identique": d["identique"]}
        if p.get("compare"):                         # aperçu seul : jamais --go ici
            nom = [] if p["compare"].lower() in ("derniere", "dernière") else ["--nom", p["compare"]]
            d = self.rs("sauvegarde", "--restaure", *nom)
            for k in ("changes", "absents", "sans_mod"):
                d[k + "_total"], d[k] = len(d[k]), d[k][:80]
            return d
        d = self.rs("sauvegarde")
        return {"dossier": d["dossier"], "total": len(d["sauvegardes"]), "sauvegardes": d["sauvegardes"][:30]}

    def red_stack_arrivages(self, p):
        d = self.rs("convention")                    # sans --fixe, --convertit ni --range : rien n'est écrit
        rows = [r for r in d["lignes"] if (p.get("texte") or "").lower() in r["cle"].lower()]
        garde = ("cle", "taille", "statut", "propose", "nexus", "convertir", "candidats", "maj_de")
        court = lambda r: {k: r[k] for k in garde if r.get(k) not in (None, "", [], False)}
        return {"compte": d["compte"], "erreur": d["erreur"], "extracteur": d["extracteur"], "total": len(rows),
                "arrivages": [court(r) for r in rows[:80]],
                "suite": "Read only: renaming, converting, filing an update, bringing back or parking are done in VS Code."}

    def red_stack_contenu(self, p):
        d = self.rs("contenu", "--cle", p["cle"], *(["--nom", p["nom"]] if p.get("nom") else []))   # sans --fixe : aperçu seul
        d.pop("fichiers", None)
        d["ops_total"], d["ops"] = len(d["ops"]), d["ops"][:150]
        d["gardes_total"], d["gardes"] = len(d["gardes"]), d["gardes"][:80]
        return d

    def red_stack_mises_a_jour(self, p):
        if p.get("ignore"):
            if not p.get("cle"):
                raise Erreur("mises à jour: `ignore` needs `cle` (the exact key of the zip).")
            return self.rs("nexus", p["ignore"], "--cle", p["cle"], "--ignore")
        d = self.rs("nexus", *(["--force"] if p.get("frais") else []))
        if p.get("mod"):
            d["lignes"] = [r for r in d["lignes"] if p["mod"].lower() in r["cle"].lower()]
        for r in d["lignes"]:
            r.pop("qui", None)
        d["hors_total"], d["hors"] = len(d["hors"]), d["hors"][:40]
        d.pop("cle_api", None)
        return d

    # ------------------------------------------------------------ protocole

    def handle(self, msg):
        m, mid = msg.get("method"), msg.get("id")
        if mid is None:                              # notification : pas de réponse
            return None
        if m == "initialize":
            return {"protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18",
                    "capabilities": {"tools": {}}, "serverInfo": {"name": "red-stack", "version": "0.18.0"},
                    "instructions": "Red Stack, mod manager for Cyberpunk 2077. The tools change a PROFILE, never the game. To write the game: "
                                    "red_stack_plan, then red_stack_demande_application, and the user confirms in VS Code. Never run `applique --go` "
                                    "in their place. The zip REPOSITORY (parking, bringing back, renaming, converting, rewriting a content, "
                                    "downloading an update) is not written from here either: those actions belong to the user, in VS Code; the tools "
                                    "prepare them read-only (red_stack_arrivages, red_stack_contenu, red_stack_mises_a_jour). Tool names, "
                                    "parameters, JSON keys and state codes are French identifiers (posé = installed, coupé = disabled, parqué = "
                                    "parked, retiré = removed, lié = linked, copié = copied); the free texts are in English."}
        if m == "ping":
            return {}
        if m == "tools/list":
            return {"tools": TOOLS}
        if m == "tools/call":
            p = msg.get("params") or {}
            fn = getattr(self, p.get("name") or "", None) if str(p.get("name")).startswith("red_stack_") else None
            if not fn:
                raise KeyError(p.get("name"))
            try:
                text = json.dumps(fn(p.get("arguments") or {}), ensure_ascii=False, indent=1)
                if len(text) > LIMIT:
                    text = text[:LIMIT] + f"\n… cut at {LIMIT} characters: narrow it with a filter."
                return {"content": [{"type": "text", "text": text}], "isError": False}
            except (Erreur, KeyError, OSError, ValueError) as e:
                return {"content": [{"type": "text", "text": f"Erreur : {e}"}], "isError": True}
        raise KeyError(m)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for k in ("depot", "jeu", "donnees", "magasin"):
        ap.add_argument("--" + k)
    ap.add_argument("--sans-magasin", action="store_true")
    srv = Serveur(ap.parse_args())
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            rep = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Unreadable JSON"}}
        else:
            try:
                res = srv.handle(msg)
                if res is None:
                    continue
                rep = {"jsonrpc": "2.0", "id": msg["id"], "result": res}
            except KeyError as e:
                rep = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32601, "message": f"Inconnu : {e}"}}
            except Exception as e:                   # le serveur ne meurt pas sur une erreur d'outil
                rep = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": f"{type(e).__name__} : {e}"}}
        sys.stdout.write(json.dumps(rep, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
