//------------------------------------------------------------------------------------------------
// Frontline Suite - Arma Reforger telemetry exporter
//
// What it does (server only; on clients it does nothing at all)
//   1. Mission start: sweeps terrain height every 100 m with World.GetSurfaceY and uploads the
//      grid to POST /api/v1/theater/init in small slices (the engine's REST body limit is 1 MB).
//   2. During the mission: queues CONTACT_FIRE / CASUALTY / SECTOR_CAPTURE events, each rounded
//      to 25 m and stripped down to BLUFOR / OPFOR / INDEP, and POSTs the queue every 5 seconds.
//
// Why the server FPS does not care
//   - Events are queued in memory (one array insert). Nothing is sent from inside a game event.
//   - HTTP goes through the engine's asynchronous RestContext.POST: the game never waits for it.
//   - The terrain sweep does a few rows, sends them, and continues on a later frame.
//
// Install: there is nothing to place in the world.
//   The addon starts itself on every scenario through a small "modded" SCR_BaseGameMode.
//   Settings (and the secret token) live in  $profile:FrontlineSuite/config.json  on the server.
//   The first run writes a template of that file for you.
//
// Every line this file prints to the console starts with [FrontlineSuite].
//
// Compiled with the Arma Reforger 1.9 Workbench (December 2026). Engine hooks used:
//   SCR_BaseGameMode.OnGameStart / GetOnControllableSpawned / GetOnControllableDestroyed /
//   GetOnControllableDeleted, SCR_MilitaryBaseSystem.GetOnBaseFactionChanged,
//   EventHandlerManagerComponent "OnProjectileShot", RestCallback.SetOnSuccess / SetOnError.
//------------------------------------------------------------------------------------------------

//------------------------------------------------------------------------------------------------
//! One listener per soldier. Remembers who it belongs to and rate-limits that soldier's
//! fire reports, so a machine gunner produces one report every few seconds, not 600 a minute.
class FS_ShotListener
{
	protected FS_Telemetry m_Telemetry;
	protected IEntity m_Shooter;
	protected float m_fNextReportMs;

	//------------------------------------------------------------------------------------------------
	void FS_ShotListener(FS_Telemetry telemetry, IEntity shooter)
	{
		m_Telemetry = telemetry;
		m_Shooter = shooter;
	}

	//------------------------------------------------------------------------------------------------
	//! Same signature the game's own SCR_DataCollectorShootingModule uses for "OnProjectileShot".
	void OnProjectileShot(int playerID, BaseWeaponComponent weapon, IEntity entity)
	{
		if (!m_Telemetry || !m_Shooter)
			return;

		float now = GetGame().GetWorld().GetWorldTime();
		if (now < m_fNextReportMs)
			return;

		m_fNextReportMs = now + m_Telemetry.GetFireCooldownMs();
		m_Telemetry.QueueEntityEvent("CONTACT_FIRE", m_Shooter, 0.6);
	}
}

//------------------------------------------------------------------------------------------------
//! The whole exporter. One instance per running mission, created by FS_Telemetry.Start().
class FS_Telemetry
{
	protected static const string CONFIG_DIR = "$profile:FrontlineSuite";
	protected static const string CONFIG_PATH = "$profile:FrontlineSuite/config.json";
	protected static const int QUANTUM_M = 25;          // anti-meta rounding
	protected static const int MAX_QUEUE = 400;         // events kept between flushes
	protected static const int MAX_CALLBACKS = 16;      // in-flight REST callbacks kept alive
	protected static const int BATCH_TIMEOUT_MS = 60000; // give up waiting for an answer after this
	protected static const int MAP_SIZE_FALLBACK = 1024; // SCR_MapEntity reports this when it has no terrain

	protected static ref FS_Telemetry s_Instance;

	// --- settings from $profile:FrontlineSuite/config.json
	protected string m_sApiUrl;
	protected string m_sServerId = "us-east-01";
	protected string m_sToken;
	protected string m_sTheater;
	protected float m_fWorldSizeOverride;
	protected string m_sBluforKeys = "US";
	protected string m_sOpforKeys = "USSR";
	protected string m_sIndepKeys = "FIA";
	protected int m_iGridResolution = 100;
	protected int m_iFlushSeconds = 5;
	protected int m_iFireCooldownSeconds = 10;
	protected int m_iRowsPerSlice = 8;
	protected bool m_bDebug;

	// --- runtime state
	protected SCR_BaseGameMode m_GameMode;
	protected RestContext m_Context;
	protected ref array<ref RestCallback> m_aCallbacks = {};
	protected ref array<string> m_aQueue = {};
	protected ref array<string> m_aInFlight = {};       // the batch the backend has not confirmed yet
	protected ref map<IEntity, ref FS_ShotListener> m_mListeners = new map<IEntity, ref FS_ShotListener>();
	protected ref array<string> m_aBlufor = {};
	protected ref array<string> m_aOpfor = {};
	protected ref array<string> m_aIndep = {};
	protected ref array<string> m_aUnmapped = {};       // faction keys already warned about

	protected bool m_bActive;
	protected bool m_bTheaterReady;
	protected bool m_bFirstBatchLogged;
	protected float m_fWorldSize;
	protected int m_iGridSide;
	protected int m_iNextRow;
	protected int m_iSliceRetries;
	protected bool m_bBatchInFlight;
	protected bool m_bBackendLost;
	protected float m_fBatchSentMs;
	protected string m_sPendingSlice;

	//------------------------------------------------------------------------------------------------
	//! Called when a mission starts. Safe to call more than once for the same mission.
	static void Start(SCR_BaseGameMode gameMode)
	{
		if (!gameMode || !Replication.IsServer())
			return;

		if (s_Instance && s_Instance.m_GameMode == gameMode)
			return;

		if (s_Instance)
			s_Instance.Stop();

		s_Instance = new FS_Telemetry();
		s_Instance.Begin(gameMode);
	}

	//------------------------------------------------------------------------------------------------
	float GetFireCooldownMs()
	{
		return m_iFireCooldownSeconds * 1000;
	}

	//------------------------------------------------------------------------------------------------
	protected void Log(string message, LogLevel level = LogLevel.NORMAL)
	{
		Print("[FrontlineSuite] " + message, level);
	}

	//------------------------------------------------------------------------------------------------
	protected void Begin(SCR_BaseGameMode gameMode)
	{
		m_GameMode = gameMode;

		if (!LoadConfig())
			return;

		if (!m_sApiUrl.EndsWith("/"))
			m_sApiUrl += "/";

		m_Context = GetGame().GetRestApi().GetContext(m_sApiUrl);
		if (!m_Context)
		{
			Log("Could not create a REST context for " + m_sApiUrl, LogLevel.ERROR);
			return;
		}

		// Header format: "key1,value1,key2,value2". The token is ALSO placed in the JSON body
		// (server_token), which the backend accepts, in case this engine build ignores headers.
		if (!m_Context.SetHeaders("Content-Type,application/json,X-Server-Token," + m_sToken))
			Log("Custom headers were not accepted by the engine; relying on the token in the body.");

		m_Context.SetTimeout(15);

		m_sBluforKeys.Split(",", m_aBlufor, true);
		m_sOpforKeys.Split(",", m_aOpfor, true);
		m_sIndepKeys.Split(",", m_aIndep, true);

		if (m_iGridResolution < 10)
			m_iGridResolution = 10;

		if (m_iFlushSeconds < 1)
			m_iFlushSeconds = 1;

		if (m_iRowsPerSlice < 1)
			m_iRowsPerSlice = 1;

		if (m_iFireCooldownSeconds < 1)
			m_iFireCooldownSeconds = 1;

		m_bActive = true;

		// Soldiers: appear, die, are removed.
		m_GameMode.GetOnControllableSpawned().Insert(OnControllableSpawned);
		m_GameMode.GetOnControllableDestroyed().Insert(OnControllableDestroyed);
		m_GameMode.GetOnControllableDeleted().Insert(OnControllableDeleted);
		ListenToExistingSoldiers();

		// Bases changing hands (Conflict and any mode built on military bases).
		SCR_MilitaryBaseSystem baseSystem = SCR_MilitaryBaseSystem.GetInstance();
		if (baseSystem)
			baseSystem.GetOnBaseFactionChanged().Insert(OnBaseFactionChanged);

		GetGame().GetCallqueue().CallLater(Flush, m_iFlushSeconds * 1000, true);

		Log("Active. server_id=" + m_sServerId + " backend=" + m_sApiUrl);
		// Let the world settle for a few seconds before measuring it.
		GetGame().GetCallqueue().CallLater(StartSweep, 3000, false);
	}

	//------------------------------------------------------------------------------------------------
	protected void Stop()
	{
		m_bActive = false;

		ScriptCallQueue queue = GetGame().GetCallqueue();
		if (queue)
		{
			queue.Remove(Flush);
			queue.Remove(StartSweep);
			queue.Remove(SweepNextSlice);
			queue.Remove(SendPendingSlice);
		}

		if (m_GameMode)
		{
			m_GameMode.GetOnControllableSpawned().Remove(OnControllableSpawned);
			m_GameMode.GetOnControllableDestroyed().Remove(OnControllableDestroyed);
			m_GameMode.GetOnControllableDeleted().Remove(OnControllableDeleted);
		}

		SCR_MilitaryBaseSystem baseSystem = SCR_MilitaryBaseSystem.GetInstance();
		if (baseSystem)
			baseSystem.GetOnBaseFactionChanged().Remove(OnBaseFactionChanged);

		m_mListeners.Clear();
		m_aQueue.Clear();
		m_aInFlight.Clear();
		m_bBatchInFlight = false;
	}

	//------------------------------------------------------------------------------------------------
	//! The mission we were started for is gone (world unloaded): shut down quietly.
	protected bool MissionStillRunning()
	{
		if (m_bActive && m_GameMode)
			return true;

		if (m_bActive)
			Stop();

		return false;
	}

	//------------------------------------------------------------------------------------------------
	protected bool LoadConfig()
	{
		JsonLoadContext ctx = new JsonLoadContext();
		if (!ctx.LoadFromFile(CONFIG_PATH))
		{
			WriteConfigTemplate();
			Log("No config found. A template was written to " + CONFIG_PATH + " - fill in api_url and server_token, then restart.", LogLevel.WARNING);
			return false;
		}

		// A key that is missing from the file keeps its built-in default.
		m_sApiUrl = ReadString(ctx, "api_url", m_sApiUrl);
		m_sServerId = ReadString(ctx, "server_id", m_sServerId);
		m_sToken = ReadString(ctx, "server_token", m_sToken);
		m_sTheater = ReadString(ctx, "theater", m_sTheater);
		m_sBluforKeys = ReadString(ctx, "blufor_faction_keys", m_sBluforKeys);
		m_sOpforKeys = ReadString(ctx, "opfor_faction_keys", m_sOpforKeys);
		m_sIndepKeys = ReadString(ctx, "indep_faction_keys", m_sIndepKeys);
		m_fWorldSizeOverride = ReadFloat(ctx, "world_size_meters", m_fWorldSizeOverride);
		m_iGridResolution = ReadInt(ctx, "grid_resolution_m", m_iGridResolution);
		m_iFlushSeconds = ReadInt(ctx, "flush_seconds", m_iFlushSeconds);
		m_iFireCooldownSeconds = ReadInt(ctx, "fire_cooldown_seconds", m_iFireCooldownSeconds);
		m_iRowsPerSlice = ReadInt(ctx, "rows_per_slice", m_iRowsPerSlice);
		m_bDebug = ReadBool(ctx, "debug", m_bDebug);

		if (m_sApiUrl.IsEmpty() || m_sToken.IsEmpty())
		{
			Log("api_url and server_token must be set in " + CONFIG_PATH + ". Telemetry is off.", LogLevel.WARNING);
			return false;
		}

		return true;
	}

	//------------------------------------------------------------------------------------------------
	protected string ReadString(JsonLoadContext ctx, string key, string fallback)
	{
		string value;
		if (ctx.ReadValue(key, value))
			return value;

		return fallback;
	}

	//------------------------------------------------------------------------------------------------
	protected int ReadInt(JsonLoadContext ctx, string key, int fallback)
	{
		int value;
		if (ctx.ReadValue(key, value))
			return value;

		return fallback;
	}

	//------------------------------------------------------------------------------------------------
	protected float ReadFloat(JsonLoadContext ctx, string key, float fallback)
	{
		float value;
		if (ctx.ReadValue(key, value))
			return value;

		return fallback;
	}

	//------------------------------------------------------------------------------------------------
	protected bool ReadBool(JsonLoadContext ctx, string key, bool fallback)
	{
		bool value;
		if (ctx.ReadValue(key, value))
			return value;

		return fallback;
	}

	//------------------------------------------------------------------------------------------------
	protected void WriteConfigTemplate()
	{
		FileIO.MakeDirectory(CONFIG_DIR);
		FileHandle file = FileIO.OpenFile(CONFIG_PATH, FileMode.WRITE);
		if (!file)
			return;

		file.WriteLine("{");
		file.WriteLine("  \"api_url\": \"\",");
		file.WriteLine("  \"server_id\": \"us-east-01\",");
		file.WriteLine("  \"server_token\": \"\",");
		file.WriteLine("  \"theater\": \"\",");
		file.WriteLine("  \"world_size_meters\": 0,");
		file.WriteLine("  \"blufor_faction_keys\": \"US\",");
		file.WriteLine("  \"opfor_faction_keys\": \"USSR\",");
		file.WriteLine("  \"indep_faction_keys\": \"FIA\",");
		file.WriteLine("  \"grid_resolution_m\": 100,");
		file.WriteLine("  \"flush_seconds\": 5,");
		file.WriteLine("  \"fire_cooldown_seconds\": 10,");
		file.WriteLine("  \"rows_per_slice\": 8,");
		file.WriteLine("  \"debug\": true");
		file.WriteLine("}");
		file.Close();
	}

	//------------------------------------------------------------------------------------------------
	// REST plumbing
	//------------------------------------------------------------------------------------------------

	//! RestContext does not keep callbacks alive, so the newest few are held here.
	protected RestCallback Track(RestCallback cb)
	{
		if (m_aCallbacks.Count() >= MAX_CALLBACKS)
			m_aCallbacks.RemoveOrdered(0);

		m_aCallbacks.Insert(cb);
		return cb;
	}

	//------------------------------------------------------------------------------------------------
	//! "HTTP 401, EREST_..., {detail...}" for the log. Never contains the token: people post these lines.
	protected string Describe(RestCallback cb)
	{
		int code = cb.GetHttpCode();
		string text = "HTTP " + code.ToString() + ", " + typename.EnumToString(ERestResult, cb.GetRestResult());

		// No answer at all: GetData() then holds our own request, token included. Leave it out.
		if (code == 0)
			return text + " (no answer from " + m_sApiUrl + ")";

		string data = cb.GetData();
		data.Replace(m_sToken, "***");
		if (data.Length() > 200)
			data = data.Substring(0, 200);

		return text + " " + data;
	}

	//------------------------------------------------------------------------------------------------
	//! One decimal, built from integers so the text is always plain JSON ("-12.4", never "1e-05").
	protected string Decimal1(float value)
	{
		int tenths = Math.Round(value * 10);
		string sign = "";
		if (tenths < 0)
		{
			sign = "-";
			tenths = -tenths;
		}

		int whole = tenths / 10;
		int rest = tenths % 10;
		return sign + whole.ToString() + "." + rest.ToString();
	}

	//------------------------------------------------------------------------------------------------
	// Elevation sweep
	//------------------------------------------------------------------------------------------------
	protected void StartSweep()
	{
		if (!MissionStillRunning())
			return;

		BaseWorld world = GetGame().GetWorld();
		vector mins, maxs;

		// Preferred: the terrain itself. Works on a dedicated server, where there is no map screen.
		float terrainSize = 0;
		GenericWorldEntity worldEntity = GetGame().GetWorldEntity();
		if (worldEntity)
		{
			GenericTerrainEntity terrain = worldEntity.GetTerrain(0, 0);
			if (terrain)
			{
				terrain.GetTerrainBoundBox(mins, maxs);
				terrainSize = Math.Max(maxs[0], maxs[2]);
			}
		}

		// Next: the in-game map, unless it is only reporting its "no terrain found" default.
		float mapSize = 0;
		SCR_MapEntity mapEntity = SCR_MapEntity.GetMapInstance();
		if (mapEntity)
			mapSize = Math.Max(mapEntity.GetMapSizeX(), mapEntity.GetMapSizeY());

		if (mapSize == MAP_SIZE_FALLBACK)
			mapSize = 0;

		// Last resort: the world's bounding box.
		world.GetBoundBox(mins, maxs);
		float boxSize = Math.Max(maxs[0], maxs[2]);

		m_fWorldSize = terrainSize;
		if (m_fWorldSize <= 0)
			m_fWorldSize = mapSize;

		if (m_fWorldSize <= 0)
			m_fWorldSize = boxSize;

		if (m_fWorldSizeOverride > 0)
			m_fWorldSize = m_fWorldSizeOverride;

		string sizes = "World size: terrain says " + Decimal1(terrainSize) + " m, map says " + Decimal1(mapSize);
		sizes += " m, bounding box says " + Decimal1(boxSize) + " m, using " + Decimal1(m_fWorldSize) + " m.";
		Log(sizes);

		if (m_fWorldSize < 500 || m_fWorldSize > 100000)
		{
			Log("That world size is not usable. Set world_size_meters in " + CONFIG_PATH + " to the terrain's side length and restart.", LogLevel.ERROR);
			Stop();
			return;
		}

		if (m_sTheater.IsEmpty())
			m_sTheater = FilePath.StripExtension(FilePath.StripPath(GetGame().GetWorldFile()));

		m_iGridSide = Math.Floor(m_fWorldSize / m_iGridResolution) + 1;
		m_iNextRow = 0;
		m_iSliceRetries = 0;
		m_bTheaterReady = false;

		string summary = "Sweeping terrain: " + m_sTheater + ", " + Decimal1(m_fWorldSize) + " m, ";
		summary += m_iGridSide.ToString() + " x " + m_iGridSide.ToString() + " samples.";
		Log(summary);
		SweepNextSlice();
	}

	//------------------------------------------------------------------------------------------------
	//! Sample a few rows, send them, and wait for the answer before doing the next few.
	protected void SweepNextSlice()
	{
		if (!MissionStillRunning())
			return;

		BaseWorld world = GetGame().GetWorld();
		int lastRow = Math.Min(m_iNextRow + m_iRowsPerSlice, m_iGridSide);
		string rows = "";

		for (int iz = m_iNextRow; iz < lastRow; iz++)
		{
			string row = "[";
			for (int ix = 0; ix < m_iGridSide; ix++)
			{
				if (ix > 0)
					row += ",";

				row += Decimal1(world.GetSurfaceY(ix * m_iGridResolution, iz * m_iGridResolution));
			}

			if (!rows.IsEmpty())
				rows += ",";

			rows += row + "]";
		}

		// Built in short steps on purpose: the script compiler rejects one long chain of "+"
		// with "Formula too complex", and that stops every script in the game from loading.
		m_sPendingSlice = "{\"server_id\":\"" + m_sServerId + "\"";
		m_sPendingSlice += ",\"server_token\":\"" + m_sToken + "\"";
		m_sPendingSlice += ",\"theater\":\"" + m_sTheater + "\"";
		m_sPendingSlice += ",\"world_size_meters\":" + Decimal1(m_fWorldSize);
		m_sPendingSlice += ",\"grid_format\":\"MGRS_8\"";
		m_sPendingSlice += ",\"elevation_sample_grid\":{\"resolution_m\":" + m_iGridResolution.ToString();
		m_sPendingSlice += ",\"row_offset\":" + m_iNextRow.ToString();
		m_sPendingSlice += ",\"total_rows\":" + m_iGridSide.ToString();
		m_sPendingSlice += ",\"heights\":[" + rows + "]}}";

		m_iNextRow = lastRow;
		SendPendingSlice();
	}

	//------------------------------------------------------------------------------------------------
	protected void SendPendingSlice()
	{
		if (!MissionStillRunning())
			return;

		RestCallback cb = new RestCallback();
		cb.SetOnSuccess(OnSliceOk);
		cb.SetOnError(OnSliceFailed);
		m_Context.POST(Track(cb), "api/v1/theater/init", m_sPendingSlice);
	}

	//------------------------------------------------------------------------------------------------
	protected void OnSliceOk(RestCallback cb)
	{
		m_iSliceRetries = 0;
		if (m_iNextRow < m_iGridSide)
		{
			// Next slice on a later frame: the sweep never hogs one tick.
			GetGame().GetCallqueue().CallLater(SweepNextSlice, 50, false);
			return;
		}

		m_sPendingSlice = "";
		m_bTheaterReady = true;
		Log("Terrain uploaded. The backend can now draw " + m_sTheater + ".");
		ReportCurrentBases();
	}

	//------------------------------------------------------------------------------------------------
	protected void OnSliceFailed(RestCallback cb)
	{
		m_iSliceRetries++;
		int code = cb.GetHttpCode();
		Log("Terrain upload failed (attempt " + m_iSliceRetries.ToString() + "): " + Describe(cb), LogLevel.WARNING);

		if (code == 401 || code == 403 || code == 413 || code == 422)
		{
			// Wrong token or rejected payload: retrying will not help.
			Log("Giving up. The reason is in the line above. For 401 or 403, check server_id / server_token in " + CONFIG_PATH + " against FLS_SERVER_TOKENS on the backend.", LogLevel.ERROR);
			Stop();
			return;
		}

		// Backend down or unreachable: try the same slice again, slower each time (max 2 min).
		int delayMs = Math.Min(120000, 5000 * m_iSliceRetries);
		GetGame().GetCallqueue().CallLater(SendPendingSlice, delayMs, false);
	}

	//------------------------------------------------------------------------------------------------
	// Event queue
	//------------------------------------------------------------------------------------------------

	//! "US" -> "BLUFOR" and so on. Unknown factions (civilians, wildlife) return "".
	protected string FactionWord(string factionKey)
	{
		if (m_aBlufor.Contains(factionKey))
			return "BLUFOR";

		if (m_aOpfor.Contains(factionKey))
			return "OPFOR";

		if (m_aIndep.Contains(factionKey))
			return "INDEP";

		// Modded factions have their own keys. Name each one once, so an empty map explains itself.
		if (!factionKey.IsEmpty() && !m_aUnmapped.Contains(factionKey))
		{
			m_aUnmapped.Insert(factionKey);
			Log("Faction '" + factionKey + "' is not in any *_faction_keys setting, so its events are ignored.");
		}

		return "";
	}

	//------------------------------------------------------------------------------------------------
	protected string FactionOf(IEntity entity)
	{
		if (!entity)
			return "";

		FactionAffiliationComponent affiliation = FactionAffiliationComponent.Cast(entity.FindComponent(FactionAffiliationComponent));
		if (!affiliation)
			return "";

		Faction faction = affiliation.GetAffiliatedFaction();
		if (!faction)
			return "";

		return FactionWord(faction.GetFactionKey());
	}

	//------------------------------------------------------------------------------------------------
	//! Rounds the position to 25 m right here, on the game server. Exact coordinates and
	//! identities never leave this function.
	void QueueEvent(string type, string faction, vector position, float weight)
	{
		if (!m_bActive || faction.IsEmpty())
			return;

		// Full (backend down for a while): the oldest report is the least useful one.
		if (m_aQueue.Count() >= MAX_QUEUE)
			m_aQueue.RemoveOrdered(0);

		int x = Math.Round(position[0] / QUANTUM_M) * QUANTUM_M;
		int z = Math.Round(position[2] / QUANTUM_M) * QUANTUM_M;

		string item = "{\"type\":\"" + type + "\",\"faction\":\"" + faction + "\"";
		item += ",\"pos\":[" + x.ToString() + "," + z.ToString() + "]";
		item += ",\"weight\":" + Decimal1(weight) + "}";
		m_aQueue.Insert(item);
	}

	//------------------------------------------------------------------------------------------------
	void QueueEntityEvent(string type, IEntity entity, float weight)
	{
		if (entity)
			QueueEvent(type, FactionOf(entity), entity.GetOrigin(), weight);
	}

	//------------------------------------------------------------------------------------------------
	//! Every flush_seconds: one asynchronous POST with everything that happened since.
	//! One batch at a time: it is kept until the backend confirms it, so a short outage loses nothing.
	protected void Flush()
	{
		if (!MissionStillRunning() || !m_bTheaterReady)
			return;

		float now = GetGame().GetWorld().GetWorldTime();
		if (m_bBatchInFlight)
		{
			if (now - m_fBatchSentMs < BATCH_TIMEOUT_MS)
				return;

			// No answer of any kind arrived. Do not let that block telemetry forever.
			RequeueInFlight();
		}

		if (m_aQueue.IsEmpty())
			return;

		string events = "";
		foreach (int i, string item : m_aQueue)
		{
			if (i > 0)
				events += ",";

			events += item;
			m_aInFlight.Insert(item);
		}

		m_aQueue.Clear();
		m_bBatchInFlight = true;
		m_fBatchSentMs = now;

		string body = "{\"server_id\":\"" + m_sServerId + "\"";
		body += ",\"server_token\":\"" + m_sToken + "\"";
		body += ",\"events\":[" + events + "]}";

		RestCallback cb = new RestCallback();
		cb.SetOnSuccess(OnBatchOk);
		cb.SetOnError(OnBatchFailed);
		m_Context.POST(Track(cb), "api/v1/telemetry/events", body);

		if (m_bDebug)
			Log("Sent a batch of " + m_aInFlight.Count().ToString() + " event(s).");
	}

	//------------------------------------------------------------------------------------------------
	//! Puts the unconfirmed batch back in front of the queue, newest reports winning if it is full.
	protected void RequeueInFlight()
	{
		int room = MAX_QUEUE - m_aQueue.Count();
		for (int i = m_aInFlight.Count() - 1; i >= 0 && room > 0; i--)
		{
			m_aQueue.InsertAt(m_aInFlight[i], 0);
			room--;
		}

		m_aInFlight.Clear();
		m_bBatchInFlight = false;
	}

	//------------------------------------------------------------------------------------------------
	protected void OnBatchOk(RestCallback cb)
	{
		m_aInFlight.Clear();
		m_bBatchInFlight = false;

		if (m_bBackendLost)
		{
			// Captures may have been squeezed out of the queue meanwhile: restate who holds what.
			m_bBackendLost = false;
			Log("Backend is answering again.");
			ReportCurrentBases();
		}

		if (m_bFirstBatchLogged)
			return;

		m_bFirstBatchLogged = true;
		Log("First telemetry batch accepted by the backend. Everything is working.");
	}

	//------------------------------------------------------------------------------------------------
	protected void OnBatchFailed(RestCallback cb)
	{
		int code = cb.GetHttpCode();

		if (code == 401 || code == 403 || code == 413 || code == 422)
		{
			// The backend read it and said no: sending the same thing again will not help.
			Log("Telemetry batch refused and dropped: " + Describe(cb), LogLevel.WARNING);
			m_aInFlight.Clear();
			m_bBatchInFlight = false;
			return;
		}

		RequeueInFlight();

		if (code == 409)
		{
			// The backend has forgotten our map (fresh database). Send it again.
			if (m_bTheaterReady)
			{
				Log("Backend lost the theater; re-uploading terrain.", LogLevel.WARNING);
				StartSweep();
			}

			return;
		}

		// Unreachable, restarting or overloaded: say it once, then keep retrying quietly.
		if (!m_bBackendLost)
			Log("Backend not answering, will keep retrying: " + Describe(cb), LogLevel.WARNING);

		m_bBackendLost = true;
	}

	//------------------------------------------------------------------------------------------------
	// Game events
	//------------------------------------------------------------------------------------------------

	//! Soldiers placed in the world, or spawned before the mission start event, never raise the
	//! spawn event for us: pick them up once.
	protected void ListenToExistingSoldiers()
	{
		AIWorld aiWorld = GetGame().GetAIWorld();
		if (aiWorld)
		{
			array<AIAgent> agents = {};
			aiWorld.GetAIAgents(agents);
			foreach (AIAgent agent : agents)
			{
				if (agent)
					OnControllableSpawned(agent.GetControlledEntity());
			}
		}

		PlayerManager playerManager = GetGame().GetPlayerManager();
		if (!playerManager)
			return;

		array<int> playerIds = {};
		playerManager.GetPlayers(playerIds);
		foreach (int playerId : playerIds)
		{
			OnControllableSpawned(playerManager.GetPlayerControlledEntity(playerId));
		}
	}

	//------------------------------------------------------------------------------------------------
	//! Any soldier (player or AI) appeared: start listening for their shots. The engine raises this
	//! for everything that can be controlled, vehicles included, hence the character check.
	protected void OnControllableSpawned(IEntity entity)
	{
		if (!m_bActive || !ChimeraCharacter.Cast(entity) || m_mListeners.Contains(entity))
			return;

		EventHandlerManagerComponent events = EventHandlerManagerComponent.Cast(entity.FindComponent(EventHandlerManagerComponent));
		if (!events)
			return;

		FS_ShotListener listener = new FS_ShotListener(this, entity);
		events.RegisterScriptHandler("OnProjectileShot", listener, listener.OnProjectileShot);
		m_mListeners.Insert(entity, listener);
	}

	//------------------------------------------------------------------------------------------------
	//! Any soldier died: one CASUALTY for their side, at the (rounded) place it happened.
	//! A destroyed vehicle raises the same event and is not a casualty.
	protected void OnControllableDestroyed(notnull SCR_InstigatorContextData instigatorContextData)
	{
		IEntity victim = instigatorContextData.GetVictimEntity();
		if (!ChimeraCharacter.Cast(victim))
			return;

		QueueEntityEvent("CASUALTY", victim, 0.9);
		StopListening(victim);
	}

	//------------------------------------------------------------------------------------------------
	protected void OnControllableDeleted(IEntity entity)
	{
		StopListening(entity);
	}

	//------------------------------------------------------------------------------------------------
	protected void StopListening(IEntity entity)
	{
		FS_ShotListener listener;
		if (!entity || !m_mListeners.Find(entity, listener))
			return;

		EventHandlerManagerComponent events = EventHandlerManagerComponent.Cast(entity.FindComponent(EventHandlerManagerComponent));
		if (events)
			events.RemoveScriptHandler("OnProjectileShot", listener, listener.OnProjectileShot);

		m_mListeners.Remove(entity);
	}

	//------------------------------------------------------------------------------------------------
	//! A military base changed hands. Signature of SCR_MilitaryBaseSystem's OnBaseFactionChangedDelegate.
	protected void OnBaseFactionChanged(SCR_MilitaryBaseComponent base, Faction faction)
	{
		if (!base || !faction)
			return;

		QueueEvent("SECTOR_CAPTURE", FactionWord(faction.GetFactionKey()), base.GetOwner().GetOrigin(), 1.0);
	}

	//------------------------------------------------------------------------------------------------
	//! Right after the map is uploaded: tell the backend who holds which base at this moment.
	protected void ReportCurrentBases()
	{
		SCR_MilitaryBaseSystem baseSystem = SCR_MilitaryBaseSystem.GetInstance();
		if (!baseSystem)
			return;

		array<SCR_MilitaryBaseComponent> bases = {};
		baseSystem.GetBases(bases);
		foreach (SCR_MilitaryBaseComponent base : bases)
		{
			if (base)
				OnBaseFactionChanged(base, base.GetFaction());
		}

		if (m_bDebug)
			Log("Reported current owners of " + bases.Count().ToString() + " base(s).");
	}
}

//------------------------------------------------------------------------------------------------
//! Starts the exporter on every scenario, with nothing to place in the world.
modded class SCR_BaseGameMode
{
	//------------------------------------------------------------------------------------------------
	protected override void OnGameStart()
	{
		super.OnGameStart();
		FS_Telemetry.Start(this);
	}
}

//------------------------------------------------------------------------------------------------
[ComponentEditorProps(category: "GameScripted/FrontlineSuite", description: "Optional. Frontline Suite already starts by itself; attach this to a game mode only if you want it listed in the prefab.")]
class FS_TelemetryComponentClass : SCR_BaseGameModeComponentClass
{
}

//------------------------------------------------------------------------------------------------
//! Optional explicit component. Does the same Start() call as the modded game mode above;
//! starting twice for one mission is harmless.
class FS_TelemetryComponent : SCR_BaseGameModeComponent
{
	//------------------------------------------------------------------------------------------------
	override void OnGameModeStart()
	{
		super.OnGameModeStart();
		FS_Telemetry.Start(GetGameMode());
	}
}
