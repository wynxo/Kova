import asyncio
import threading
from datetime import datetime

import httpx
import pytest

from kova.agent import Agent, bound_run_command_result, select_tools, trim_history
from kova.config import load_config
from kova.memory import Memory
from kova.store import Store
from kova.tools import Tool, ToolContext, build_tools
from tests.fake_model import FakeModel, text, tool


@pytest.fixture
def setup(tmp_path):
    cfg = load_config(tmp_path)
    store = Store(tmp_path / 'db.sqlite')
    memory = Memory(cfg.memory_path)
    tools = build_tools(ToolContext(cfg, store, memory, lambda: datetime.now().astimezone()))
    chat = store.create_chat()
    return cfg, store, memory, tools, chat['id']


async def run(setup, scripts, message='hello'):
    cfg, store, memory, tools, chat_id = setup
    fake = FakeModel(scripts)
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    events = [event async for event in agent.run_turn(chat_id, message)]
    return events, fake


def _sent_tools(fake, request=0):
    """The tool names of one request the model received."""
    return [t['function']['name'] for t in fake.requests[request].get('tools', [])]



def test_run_command_result_is_bounded_without_breaking_json():
    import json

    original = {'ok': True, 'output': ('line\\n' * 12_000), 'exit_code': 0,
                'truncated': False, 'sandboxed': False, 'cwd': '/tmp'}
    bounded = bound_run_command_result(json.dumps(original), limit=500)
    parsed = json.loads(bounded)
    assert len(bounded) <= 500
    assert parsed['ok'] is True
    assert parsed['truncated'] is True
    assert len(parsed['output']) < len(original['output'])


def test_select_tools():
    tools = {name: Tool(name, 'test', {'type': 'object'}, lambda args: 'ok')
             for name in ('web_search', 'web_fetch', 'write_file', 'memory_save')}
    assert list(select_tools('work', True, tools)) == list(tools)
    assert list(select_tools('work', False, tools)) == ['write_file', 'memory_save']
    assert list(select_tools('chat', True, tools)) == ['web_search', 'web_fetch']
    assert select_tools('chat', False, tools) == {}


async def test_work_mode_sends_all_tools(setup):
    _, fake = await run(setup, [text('Hi')])
    assert _sent_tools(fake) == ['web_search', 'web_fetch', 'list_files', 'read_file',
                                 'write_file', 'search_files', 'edit_file', 'reminder_add', 'reminder_list',
                                 'job_add', 'job_list', 'job_remove',
                                 'skill_load', 'skill_list', 'skill_write', 'skill_remove',
                                 'recall', 'search_chats',
                                 'memory_add', 'memory_patch', 'memory_remove', 'memory_list',
                                 'memory_search', 'memory_save',
                                 'system_info', 'ask_user', 'run_command', 'update_plan', 'delegate_analysis']
    assert 'Current mode: work' in fake.requests[0]['messages'][0]['content']


async def test_chat_mode_sends_only_web_tools(setup):
    setup[1].update_chat(setup[4], mode='chat')
    _, fake = await run(setup, [text('Hi')])
    assert _sent_tools(fake) == ['web_search', 'web_fetch']
    prompt = fake.requests[0]['messages'][0]['content']
    assert 'Current mode: chat' in prompt
    assert 'chat mode' in prompt


async def test_chat_mode_without_web_sends_no_tools(setup):
    setup[1].update_chat(setup[4], mode='chat', web=False)
    _, fake = await run(setup, [text('Hi')])
    assert 'tools' not in fake.requests[0]


async def test_work_mode_without_web_keeps_other_tools(setup):
    setup[1].update_chat(setup[4], web=False)
    _, fake = await run(setup, [text('Hi')])
    assert 'web_search' not in _sent_tools(fake) and 'web_fetch' not in _sent_tools(fake)
    assert 'write_file' in _sent_tools(fake) and 'memory_save' in _sent_tools(fake)


async def test_chat_mode_remembers_but_never_saves(setup):
    setup[2].save('Dog', 'Rex is my dog')
    setup[1].update_chat(setup[4], mode='chat')
    _, fake = await run(setup, [text('Hi')], 'dog')
    prompt = fake.requests[0]['messages'][0]['content']
    assert '## Dog\nRex is my dog' in prompt  # memory is still read into the prompt
    assert 'memory_save' not in prompt


async def test_chat_mode_rejects_work_tools(setup):
    setup[1].update_chat(setup[4], mode='chat')
    cfg, store, memory, tools, chat_id = setup
    fake = FakeModel([tool('memory_save', {'title': 'Dog', 'body': 'Rex'}), text('Ok')])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    events = [event async for event in agent.run_turn(chat_id, 'hello')]
    assert any(e.get('summary') == 'Error: unknown tool memory_save' and not e['ok']
               for e in events if e['type'] == 'tool_result')
    assert memory.get('dog') is None  # nothing was actually saved


async def test_plain_answer(setup):
    events, _ = await run(setup, [text('Hello!')])
    assert events[-1]['type'] == 'done'
    assert setup[1].get_messages(setup[4]) == [
        {'role': 'user', 'content': 'hello'}, {'role': 'assistant', 'content': 'Hello!'}]
    assert setup[1].get_chat(setup[4])['title'] == 'hello'


async def test_tool_loop(setup):
    events, fake = await run(setup, [tool('memory_save', {'title': 'Dog', 'body': 'Rex'}), text('Saved')])
    assert setup[2].get('dog').body == 'Rex'
    assert any(m['role'] == 'tool' and 'Saved memory' in m['content'] for m in fake.requests[1]['messages'])
    assert any(e['type'] == 'tool_result' and e['ok'] for e in events)
    completed = next(e for e in events if e['type'] == 'tool_call')
    assert completed['index'] == 0


async def test_bad_tool_args_reported_to_model(setup):
    script = [{'tool_calls': [{'index': 0, 'id': 'x', 'function': {'name': 'memory_save', 'arguments': '{'}}]}]
    events, fake = await run(setup, [script, text('Oops')])
    assert any(e.get('summary') == 'Error: arguments were not valid JSON' and not e['ok'] for e in events if e['type'] == 'tool_result')
    assert fake.requests[1]['messages'][-1]['content'] == 'Error: arguments were not valid JSON'


async def test_unknown_tool(setup):
    events, _ = await run(setup, [tool('missing', {}), text('Oops')])
    assert any(e.get('summary') == 'Error: unknown tool missing' and not e['ok'] for e in events if e['type'] == 'tool_result')


async def test_max_steps_then_final_answer(setup):
    events, fake = await run(setup,
                             [tool('missing', {'i': i}, f'call{i}') for i in range(11)] + [text('Done')])
    assert len(fake.requests) == 11
    assert 'tools' not in fake.requests[-1]
    assert events[-1]['type'] == 'done'


async def test_model_down_yields_error_and_keeps_user_message(setup):
    def fail(request):
        raise httpx.ConnectError('down', request=request)
    cfg, store, memory, tools, chat_id = setup
    agent = Agent(cfg, store, memory, tools, transport=httpx.MockTransport(fail))
    events = [event async for event in agent.run_turn(chat_id, 'hello')]
    assert events[-1]['type'] == 'error'
    assert store.get_messages(chat_id) == [{'role': 'user', 'content': 'hello'}]


async def test_system_prompt_identity(setup):
    setup[2].save('Dog', 'Rex is my dog')
    _, fake = await run(setup, [text('Hi')], 'dog')
    prompt = fake.requests[0]['messages'][0]['content']
    assert prompt.startswith('You are Kova')
    assert '## Dog\nRex is my dog' in prompt


async def test_system_prompt_shows_memory_budget_and_usage(setup):
    setup[2].save('Dog', 'Rex is my dog', ['pets'])
    used = setup[2].usage()
    _, fake = await run(setup, [text('Hi')], 'dog')
    prompt = fake.requests[0]['messages'][0]['content']
    assert f'memory {used:,} of 8,000 chars used' in prompt
    assert 'over-budget writes fail' in prompt
    assert '## Dog\nRex is my dog' in prompt


async def test_over_budget_memory_tool_reports_the_error_instead_of_truncating(setup):
    setup[2].budget = 12
    events, fake = await run(setup, [
        tool('memory_add', {'title': 'Dog', 'body': 'Rex is a very good boy'}),
        text('Could not save'),
    ])
    result = next(e for e in events if e['type'] == 'tool_result')
    assert result['name'] == 'memory_add' and result['ok'] is False
    assert 'over budget by' in result['summary']
    assert setup[2].list() == []
    assert fake.requests[1]['messages'][-1]['content'].startswith('Error: Memory over budget')


def test_trim_history_keeps_latest_user():
    messages = [{'role': 'user' if i % 2 == 0 else 'tool', 'content': str(i) * 100} for i in range(20)]
    trimmed = trim_history(messages, 100, 0)
    assert messages[18] in trimmed
    assert trimmed[0]['role'] != 'tool'


async def test_sync_tool_does_not_block_event_loop_and_awaitable_is_awaited(setup):
    started, release = threading.Event(), threading.Event()
    def blocking(args):
        started.set()
        assert release.wait(10)
        async def result():
            return 'completed'
        return result()
    setup[3]['blocking'] = Tool('blocking', 'test', {'type': 'object'}, blocking)
    cfg, store, memory, tools, chat_id = setup
    fake = FakeModel([tool('blocking', {}), text('Done')])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    async def collect():
        return [event async for event in agent.run_turn(chat_id, 'hello')]
    task = asyncio.create_task(collect())
    try:
        assert await asyncio.to_thread(started.wait, 10)  # slow CI runners need headroom
    finally:
        release.set()
    events = await task
    assert any(e.get('summary') == 'completed' and e['ok'] for e in events if e['type'] == 'tool_result')


def test_repair_tool_pairs_fills_missing_results():
    from kova.agent import repair_tool_pairs

    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "x", "arguments": "{}"}},
            {"id": "b", "type": "function", "function": {"name": "x", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "ok"},
        {"role": "user", "content": "again"},
    ]
    fixed = repair_tool_pairs(msgs)
    assert [m.get("tool_call_id") for m in fixed if m["role"] == "tool"] == ["a", "b"]
    assert fixed[-1] == {"role": "user", "content": "again"}
    assert repair_tool_pairs(fixed) == fixed


@pytest.mark.real_default
async def test_fresh_install_asks_for_setup_instead_of_calling_a_model(tmp_path):
    from kova.agent import Agent
    from kova.config import load_config
    from kova.memory import Memory
    from kova.store import Store

    cfg = load_config(tmp_path)
    agent = Agent(cfg, Store(tmp_path / "kova.db"), Memory(tmp_path / "memory"), {})
    chat = agent.store.create_chat()
    events = [e async for e in agent.run_turn(chat["id"], "hi")]
    assert events == [{"type": "error", "message": "No model is set up yet. Run: kova setup"}]


async def test_removing_the_last_model_still_asks_for_setup(tmp_path):
    from kova.agent import Agent
    from kova.config import load_config
    from kova.memory import Memory
    from kova.store import Store

    cfg = load_config(tmp_path)
    cfg.models.clear()
    cfg.active = ''
    agent = Agent(cfg, Store(tmp_path / "kova.db"), Memory(tmp_path / "memory"), {})
    chat = agent.store.create_chat()
    events = [e async for e in agent.run_turn(chat["id"], "hi")]
    assert events == [{"type": "error", "message": "No model is set up yet. Run: kova setup"}]


async def test_tool_wire_metadata_survives_store_and_next_round(setup):
    script = tool('memory_search', {'query':'hello'})
    script[0]['tool_calls'][0]['extra_content'] = {'google': {'thought_signature': 'opaque-signature'}}
    events, fake = await run(setup, [script, text('Found it')])
    assert events[-1]['type'] == 'done'
    assistant = next(m for m in fake.requests[1]['messages'] if m.get('tool_calls'))
    assert assistant['tool_calls'][0]['extra_content'] == {'google': {'thought_signature': 'opaque-signature'}}
    saved = next(m for m in setup[1].get_messages(setup[4]) if m.get('tool_calls'))
    assert saved['tool_calls'][0]['extra_content'] == assistant['tool_calls'][0]['extra_content']


async def test_tool_argument_snapshots_are_coalesced_but_final_state_arrives_before_execution(setup, monkeypatch):
    from kova import agent as agent_module

    # Keep a deterministic window: only the first preview and final flush pass.
    monkeypatch.setattr(agent_module, 'TOOL_PREVIEW_INTERVAL', 60.0)
    setup[3]['inspect_test'] = Tool('inspect_test', 'test', {'type': 'object'}, lambda args: 'x' * 1000)
    fragments = tool('inspect_test', {'content': 'hello'}, chunk_size=1)
    events, _ = await run(setup, [[{'reasoning_content': 'thinking now'}, *fragments], text('done')])
    drafts = [e for e in events if e['type'] == 'tool_call_delta']
    complete_index = next(i for i, e in enumerate(events) if e['type'] == 'tool_call')
    assert len(drafts) == 2, 'rapid token-sized snapshots collapse to first preview plus final flush'
    assert drafts[-1]['arguments'] == '{"content": "hello"}', 'the final snapshot is flushed before execution'
    assert events.index(drafts[-1]) < complete_index
    result = next(e for e in events if e['type'] == 'tool_result')
    assert result['output'] == 'x' * 1000 and len(result['summary']) == 200
    assert events[0] == {'type': 'reasoning', 'text': 'thinking now'}


@pytest.mark.parametrize('permission', ['manual', 'auto'])
async def test_scheduled_script_asks_even_with_chat_sandbox(setup, monkeypatch, permission):
    from kova import sandbox

    cfg, store, memory, tools, chat_id = setup
    monkeypatch.setattr(sandbox, 'available', lambda **kwargs: True)
    store.update_chat(chat_id, permission=permission)
    fake = FakeModel([tool('job_add', {'text': 'Repeat', 'schedule': 'every 1h',
                                      'command': 'echo hi'}), text('Denied')])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    approvals = []
    async for event in agent.run_turn(chat_id, 'Schedule it'):
        if event['type'] == 'approval':
            approvals.append(event)
            agent.approvals.answer(chat_id, event['id'], 'deny')
    assert len(approvals) == 1
    assert approvals[0]['tool'] == 'job_add'
    assert store.list_jobs() == []


# ------------------------------------------------------------------- bots (1.2)
@pytest.fixture
def bot_setup(tmp_path):
    """Like ``setup``, but with a working folder inside the test's own home."""
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "Kova Files"
    cfg.files_path.mkdir()
    store = Store(tmp_path / "db.sqlite")
    memory = Memory(cfg.memory_path)
    tools = build_tools(ToolContext(cfg, store, memory, lambda: datetime.now().astimezone()))
    chat = store.create_chat()
    return cfg, store, memory, tools, chat["id"]


def make_bot(**overrides):
    from kova.bots import BotDefinition, BotModel, BotPermissions

    values = dict(id="researcher", name="Researcher", handle="researcher",
                  persona="You research questions and cite sources.",
                  model=BotModel(name=""), permissions=BotPermissions(tools=("web_*", "read_file")))
    values.update(overrides)
    return BotDefinition(**values)


async def test_a_bot_sees_only_the_tools_its_allowlist_names(bot_setup):
    from kova.actors import Actor

    cfg, store, memory, tools, chat_id = bot_setup
    actor = Actor.for_chat(store.get_chat(chat_id), make_bot(), files_path=cfg.files_path)
    fake = FakeModel([text("Hi")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    events = [event async for event in agent.run_turn(chat_id, "hello", actor=actor)]
    assert events[-1]["type"] == "done"
    assert _sent_tools(fake) == ["web_search", "web_fetch", "read_file"]
    prompt = fake.requests[0]["messages"][0]["content"]
    assert prompt.startswith("You are Researcher")
    assert "Your role:\nYou research questions and cite sources." in prompt
    assert actor.folder.is_dir(), "a bot's own folder is created on first use"


async def test_a_bot_cannot_exceed_its_ceiling_even_in_a_full_chat(bot_setup, monkeypatch, no_sandbox):
    from kova import tools as tools_module
    from kova.actors import Actor
    from kova.bots import BotPermissions
    from kova.tools import commands, core

    cfg, store, memory, tools, chat_id = bot_setup
    store.update_chat(chat_id, permission="full")
    ran = []

    async def fake_run(*args, **kwargs):
        ran.append(args)
        return {"ok": True, "output": ""}

    monkeypatch.setattr(commands, "run_command", fake_run)
    monkeypatch.setattr(core, "run_command", fake_run)
    bot = make_bot(permissions=BotPermissions(ceiling="manual", tools=("run_command",)))
    actor = Actor.for_chat(store.get_chat(chat_id), bot, files_path=cfg.files_path)
    assert actor.permission == "manual"
    fake = FakeModel([tool("run_command", {"command": "echo hi"}), text("Denied")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    approvals = []
    async for event in agent.run_turn(chat_id, "run it", actor=actor):
        if event["type"] == "approval":
            approvals.append(event)
            agent.approvals.answer(chat_id, event["id"], "deny")
    assert len(approvals) == 1 and approvals[0]["tool"] == "run_command"
    assert ran == [], "Full on the chat cannot lift the bot's own Manual ceiling"


async def test_a_bot_uses_its_own_model(bot_setup):
    from kova.actors import Actor
    from kova.bots import BotModel
    from kova.config import ModelEntry

    cfg, store, memory, tools, chat_id = bot_setup
    cfg.models.append(ModelEntry(name="big", base_url="http://big.test/v1", model="big-model"))
    actor = Actor.for_chat(store.get_chat(chat_id), make_bot(model=BotModel(name="big")),
                           files_path=cfg.files_path)
    fake = FakeModel([text("Hi")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    [event async for event in agent.run_turn(chat_id, "hello", actor=actor)]
    assert fake.requests[0]["model"] == "big-model"


async def test_a_removed_bot_model_falls_back_to_the_chats(bot_setup):
    from kova.actors import Actor
    from kova.bots import BotModel

    cfg, store, memory, tools, chat_id = bot_setup
    actor = Actor.for_chat(store.get_chat(chat_id), make_bot(model=BotModel(name="ghost")),
                           files_path=cfg.files_path)
    fake = FakeModel([text("Hi")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    [event async for event in agent.run_turn(chat_id, "hello", actor=actor)]
    assert fake.requests[0]["model"] == "test-model"


async def test_a_bot_sends_its_output_limit_with_the_request(bot_setup):
    from kova.actors import Actor
    from kova.bots import BotGroup

    cfg, store, memory, tools, chat_id = bot_setup
    actor = Actor.for_chat(store.get_chat(chat_id), make_bot(group=BotGroup(max_output_tokens=1234)),
                           files_path=cfg.files_path)
    fake = FakeModel([text("Hi")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    [event async for event in agent.run_turn(chat_id, "hello", actor=actor)]
    assert fake.requests[0]["max_tokens"] == 1234


async def test_a_bot_max_rounds_caps_model_calls(bot_setup):
    from kova.actors import Actor
    from kova.bots import BotGroup

    cfg, store, memory, tools, chat_id = bot_setup
    actor = Actor.for_chat(store.get_chat(chat_id), make_bot(group=BotGroup(max_rounds=2)),
                           files_path=cfg.files_path)
    fake = FakeModel([tool("memory_search", {"query": "x"}), text("done")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    events = [event async for event in agent.run_turn(chat_id, "hello", actor=actor)]
    assert len(fake.requests) == 2
    assert "tools" not in fake.requests[1], "the last allowed round answers in text"
    assert events[-1]["type"] == "done"


async def test_actor_none_is_todays_work_mode_prompt_and_tools(bot_setup):
    """The guarantee this whole layer rests on: no actor, no change."""
    cfg, store, memory, tools, chat_id = bot_setup
    fake = FakeModel([text("Hi")])
    agent = Agent(cfg, store, memory, tools, transport=fake.transport)
    [event async for event in agent.run_turn(chat_id, "hello")]
    prompt = fake.requests[0]["messages"][0]["content"]
    assert prompt.startswith("You are Kova")
    assert "Your role:" not in prompt
    assert "run_command" in _sent_tools(fake), "work mode still offers every tool"
    assert "max_tokens" not in fake.requests[0]
