# Medieval Nations Simulation

A persistent, real-time simulation of medieval nations with AI-powered NPCs.

## Architecture

- **Backend**: FastAPI with async tick engine
- **Database**: PostgreSQL + pgvector for NPC memory embeddings
- **LLM**: Ollama with Llama 3.2 1B for NPC conversations
- **Frontend**: Vanilla JS/HTML with Canvas map and WebSocket real-time updates

## Features

- Persistent simulation that runs 24/7 (10-minute ticks)
- Weather system affecting agriculture and NPC behavior
- Population growth/decline based on food availability
- AI-powered NPC conversations with emotional continuity
- Real-time visualization with interactive map
- Multiple nations with independent economies

## Setup

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Set up PostgreSQL with pgvector:
```sql
CREATE DATABASE medieval_sim;
CREATE EXTENSION vector;
```

3. Configure environment variables:
```bash
cp .env.example .env
# Edit .env with your settings
```

4. Start Ollama and pull the model:
```bash
ollama pull llama3.2:1b
```

5. Run the simulation:
```bash
uvicorn simulation.main:app --host 0.0.0.0 --port 8000 --reload
```

6. Open your browser to http://localhost:8000

## Project Structure

```
simulation/
├── main.py              # FastAPI application
├── engine.py            # Main simulation engine
├── models/
│   ├── world.py         # World grid and terrain
│   ├── nation.py        # Nation model
│   └── npc.py           # NPC model with memory
├── services/
│   ├── weather_service.py    # Weather generation
│   ├── agriculture_service.py # Crop growth logic
│   └── batching.py          # LLM conversation batching
└── frontend/
    ├── index.html       # Main UI
    └── app.js           # Frontend application
```

## API Endpoints

- `GET /api/status` - Simulation status
- `GET /api/nations` - All nations
- `GET /api/nations/{id}` - Specific nation
- `GET /api/npcs/{id}` - Specific NPC
- `GET /api/events` - Recent events
- `POST /api/nations/{id}/npcs/{id}/dialogue` - Request NPC dialogue
- `WS /ws` - WebSocket for real-time updates

## Configuration

Key settings in `.env`:
- `SIMULATION_TICK_INTERVAL`: Seconds per game day (default: 60 = 10 minutes)
- `LLM_BATCH_SIZE`: Number of conversations to batch together
- `MAX_CONCURRENT_OLLAMA_REQUESTS`: Parallel LLM requests
