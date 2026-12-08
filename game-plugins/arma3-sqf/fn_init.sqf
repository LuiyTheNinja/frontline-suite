/*
    Frontline Suite - Arma 3 telemetry exporter
    ===========================================
    Runs on every machine; all collecting, rounding and logging happens on
    the server. Clients only tell the server "one of my soldiers just fired".

    What it does
      1. At mission start: sweeps terrain height every 100 m across the whole
         map with getTerrainHeightASL (works on any vanilla or modded terrain).
      2. During the mission: notes WHERE fighting happens (shots, deaths,
         sector captures), rounds every position to 25 m, forgets WHO it was,
         and hands the notes over in one batch every 5 seconds.

    How the notes leave the game
      SQF has no command that can make a web request, so this script writes
      short "FLS|..." lines into the server log (.rpt). The small companion
      program rpt_forwarder.py (same folder) reads those lines and POSTs them
      to the Frontline Suite backend. No extension DLL, nothing for BattlEye
      to object to, and it keeps working after game updates.

    Install (pick one). The script must run on EVERY machine (server, clients,
    headless clients): the engine only reports a shot reliably on the machine
    that owns the shooter, so each machine reports its own units to the server.
      A) Mission folder:   copy this file in, then in init.sqf (NOT initServer.sqf):
             [] execVM "fn_init.sqf";
      B) CfgFunctions:     put this file in  <mission>\frontline\  and add to
         description.ext:
             class CfgFunctions {
                 class FLS { class telemetry { file = "frontline";
                     class init { postInit = 1; }; }; };
             };
      If your mission uses a CfgRemoteExec whitelist (mode = 1), also allow:
             class CfgRemoteExec { class Functions {
                 class FLS_fnc_srvFire { allowedTargets = 2; }; }; };

    Optional settings (set BEFORE this script runs, e.g. top of initServer.sqf)
      FLS_serverId      = "us-east-01";  // must match the backend token entry
      FLS_gridRes       = 100;           // metres between elevation samples
      FLS_flushSeconds  = 5;             // batch interval
      FLS_fireCooldown  = 10;            // seconds between fire reports per unit

    Reporting sectors from your own framework (KP Liberation, custom scripts...)
      [getPos _flag, west] call FLS_fnc_reportSector;

    Works on any current Arma 3 version. Do not start the server with -noLogs.
*/

if (!isNil "FLS_started") exitWith {};
FLS_started = true;

if (isNil "FLS_fireCooldown") then { FLS_fireCooldown = 10 };

// ------------------------------------------------------------------ every machine
// A shot is only reported reliably where the shooter is local, so each
// machine watches the soldiers it owns and tells the server "this unit fired".
// It sends no position and no side: the server works those out itself, so a
// tampered client cannot invent contacts somewhere else on the map.
FLS_fnc_onFired = {
    params ["_unit", "_weapon"];
    if (!local _unit) exitWith {};
    if (time < (_unit getVariable ["FLS_nextFire", 0])) exitWith {};
    _unit setVariable ["FLS_nextFire", time + FLS_fireCooldown];
    private _heavy = _weapon isEqualTo (secondaryWeapon _unit);
    if (isServer) then {
        if (!isNil "FLS_fnc_srvFire") then { [_unit, _heavy] call FLS_fnc_srvFire };
    } else {
        [_unit, _heavy] remoteExecCall ["FLS_fnc_srvFire", 2];
    };
};

// Tag every soldier this machine owns, once. Runs in the scheduler (never
// blocks a frame) and picks up respawns, reinforcements and units handed over
// from another machine every 10 seconds.
[] spawn {
    while { true } do {
        {
            if (local _x && { !(_x getVariable ["FLS_tagged", false]) }) then {
                _x setVariable ["FLS_tagged", true];
                _x addEventHandler ["FiredMan", { _this call FLS_fnc_onFired }];
            };
        } forEach allUnits;
        uiSleep 10;
    };
};

// Everything below is the server's job only.
if (!isServer) exitWith {};

// ------------------------------------------------------------------ settings
if (isNil "FLS_serverId")     then { FLS_serverId = "us-east-01" };
if (isNil "FLS_gridRes")      then { FLS_gridRes = 100 };
if (isNil "FLS_flushSeconds") then { FLS_flushSeconds = 5 };
publicVariable "FLS_fireCooldown";

FLS_QUANTUM   = 25;     // anti-meta: positions are rounded to this many metres
FLS_MAX_BATCH = 400;    // hard cap on events per flush
FLS_ROW_CHUNK = 80;     // elevation samples per log line (.rpt lines are length-limited)
FLS_queue     = [];

// ------------------------------------------------------------------ helpers

// Side -> faction word. Civilians and unknowns return "" and are ignored.
FLS_fnc_faction = {
    params ["_side"];
    switch (_side) do {
        case west:        { "BLUFOR" };
        case east:        { "OPFOR" };
        case independent: { "INDEP" };
        default           { "" };
    };
};

// A dead unit no longer answers "which side are you on?", so we remember the
// answer while it is alive and fall back to its config side.
FLS_fnc_unitFaction = {
    params ["_unit"];
    private _faction = _unit getVariable ["FLS_faction", ""];
    if (_faction isEqualTo "") then {
        _faction = [side group _unit] call FLS_fnc_faction;
    };
    if (_faction isEqualTo "") then {
        _faction = switch (getNumber (configFile >> "CfgVehicles" >> typeOf _unit >> "side")) do {
            case 0:  { "OPFOR" };
            case 1:  { "BLUFOR" };
            case 2:  { "INDEP" };
            default  { "" };
        };
    };
    _faction
};

// Queue one event. Position is quantized here, on the game server, so an
// exact coordinate never leaves this machine.
FLS_fnc_queue = {
    params ["_type", "_faction", "_pos", "_weight"];
    if (_faction isEqualTo "") exitWith {};
    if (count FLS_queue >= FLS_MAX_BATCH) exitWith {};
    private _px = (round ((_pos select 0) / FLS_QUANTUM)) * FLS_QUANTUM;
    private _py = (round ((_pos select 1) / FLS_QUANTUM)) * FLS_QUANTUM;
    FLS_queue pushBack [_type, _faction, _px, _py, _weight];
};

// Public: report a sector / objective changing hands.
FLS_fnc_reportSector = {
    params ["_pos", "_side"];
    ["SECTOR_CAPTURE", [_side] call FLS_fnc_faction, _pos, 1] call FLS_fnc_queue;
};

// ------------------------------------------------------------------ combat events

// Somebody died -> CASUALTY for the victim's side, at the place it happened.
addMissionEventHandler ["EntityKilled", {
    params ["_unit"];
    if !(_unit isKindOf "CAManBase") exitWith {};
    ["CASUALTY", [_unit] call FLS_fnc_unitFaction, getPosASL _unit, 0.9] call FLS_fnc_queue;
}];

// A machine says one of its soldiers fired -> CONTACT_FIRE. The server
// applies its own cooldown per unit, so even a client that spams this call
// produces at most one report every FLS_fireCooldown seconds.
FLS_fnc_srvFire = {
    params [["_unit", objNull, [objNull]], ["_heavy", false, [false]]];
    if (isNull _unit || { !(_unit isKindOf "CAManBase") }) exitWith {};
    if (time < (_unit getVariable ["FLS_srvNextFire", 0])) exitWith {};
    _unit setVariable ["FLS_srvNextFire", time + FLS_fireCooldown - 1];
    ["CONTACT_FIRE", [_unit] call FLS_fnc_unitFaction, getPosASL _unit, [0.6, 0.8] select _heavy] call FLS_fnc_queue;
};

// Remember each soldier's side while he is alive (a dead unit forgets it).
[] spawn {
    while { true } do {
        {
            if ((_x getVariable ["FLS_faction", ""]) isEqualTo "") then {
                _x setVariable ["FLS_faction", [side group _x] call FLS_fnc_faction];
            };
        } forEach allUnits;
        uiSleep 10;
    };
};

// Vanilla "Sector" modules report their own captures. Other frameworks call
// FLS_fnc_reportSector themselves.
[] spawn {
    uiSleep 10;
    {
        private _owner = _x getVariable ["owner", sideUnknown];
        if (_owner in [west, east, independent]) then {
            [getPosASL _x, _owner] call FLS_fnc_reportSector;
        };
        [_x, "ownerChanged", {
            params ["_sector", "_owner"];
            [getPosASL _sector, _owner] call FLS_fnc_reportSector;
        }] call BIS_fnc_addScriptedEventHandler;
    } forEach (missionNamespace getVariable ["BIS_fnc_moduleSector_sectors", []]);
};

// ------------------------------------------------------------------ elevation sweep
// One pass over the map, a row at a time. Scheduled code is paused by the
// engine after 3 ms per frame, so even a 30 km terrain cannot dent server FPS.
[] spawn {
    uiSleep 1;
    private _size = worldSize;
    private _res  = FLS_gridRes;
    private _n    = floor (_size / _res) + 1;

    diag_log text format ["FLS|I|%1|%2|%3|%4|%5", FLS_serverId, worldName, _size, _res, _n];
    for "_iy" from 0 to (_n - 1) do {
        private _row = [];
        for "_ix" from 0 to (_n - 1) do {
            _row pushBack ((round ((getTerrainHeightASL [_ix * _res, _iy * _res]) * 10)) / 10);
        };
        for "_c" from 0 to (_n - 1) step FLS_ROW_CHUNK do {
            diag_log text format ["FLS|R|%1|%2|%3", _iy, _c, (_row select [_c, FLS_ROW_CHUNK]) joinString ","];
        };
        if (_iy % 16 == 15) then { uiSleep 0.05 };
    };
    diag_log text format ["FLS|D|%1", _n];
};

// ------------------------------------------------------------------ 5-second batcher
[] spawn {
    while { true } do {
        uiSleep FLS_flushSeconds;
        private _batch = [];
        // isNil runs its code in one go, so no event can slip in between
        // "copy the queue" and "empty the queue".
        isNil { _batch = FLS_queue; FLS_queue = []; };
        if (count _batch > 0) then {
            {
                _x params ["_type", "_faction", "_px", "_py", "_weight"];
                diag_log text format ["FLS|E|%1|%2|%3|%4|%5", _type, _faction, _px, _py, _weight];
            } forEach _batch;
            diag_log text format ["FLS|F|%1", count _batch];
        };
    };
};

diag_log text format ["FLS|HELLO|%1|%2", FLS_serverId, worldName];
