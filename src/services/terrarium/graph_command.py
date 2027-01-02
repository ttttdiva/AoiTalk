"""AoiTalk's work-chat command, loaded inside the unmodified KT process."""

import json

from kohakuterrarium.modules.plugin.base import BasePlugin
from kohakuterrarium.modules.user_command.base import BaseUserCommand, CommandLayer, UserCommandResult
from kohakuterrarium.terrarium.creature.naming import as_member, root_id
from kohakuterrarium.terrarium.graph.ownership import ancestors, descendants
from kohakuterrarium.terrarium.spawn.budget import spawn_limit
from kohakuterrarium.terrarium.tools.changes import LocalChanges


def _payers(members, child, line):
    # KT costs propagate only as far as the first privileged ancestor.
    if members[child].is_privileged:
        return set()
    team = set()
    for cid in line:
        team.add(cid)
        if members[cid].is_privileged:
            break
    return team


class GraphPlugin(BasePlugin):
    name = "aoitalk_graph"
    copied_to_subagents = False

    def contribute_user_commands(self):
        return {Parent.name: Parent()}


class Parent(BaseUserCommand):
    name = "aoitalk-parent"
    description = "仕事のチャットで親を変更"
    layer = CommandLayer.AGENT
    closed_to_limited = True
    runs_code = False

    async def _execute(self, args, context):
        engine = context.extra.get("engine")
        caller = context.extra.get("creature_id")
        if engine is None or not caller or context.extra.get("is_operator") is not True:
            raise ValueError("仕事のチャットから操作してください")
        data = json.loads(args)
        if not isinstance(data, dict) or data.keys() != {"graph_id", "root", "child", "parent"} or not all(
            isinstance(v, str) and v for v in data.values()
        ):
            raise ValueError("親子の指定が正しくありません")
        actor = engine.get_creature(caller)
        if not actor.is_privileged or actor.agent is not context.agent or actor.graph_id != data["graph_id"]:
            raise ValueError("担当が変わりました")
        graph = engine.get_graph(actor.graph_id)
        members = {cid: engine.get_creature(cid) for cid in graph.resident_ids}
        root, child, parent = data["root"], data["child"], data["parent"]
        if not {caller, root, child, parent} <= members.keys() or root != root_id(map(as_member, members.values())):
            raise ValueError("同じ仕事の担当を指定してください")
        if child == root or child == parent or child in ancestors(graph, parent):
            raise ValueError("この親子関係には変更できません")
        if graph.parent_links.get(child) == parent:
            return UserCommandResult()

        # A shared ancestor already counts the whole branch. KT's generation and
        # individual permissions stay as assigned at birth, just as on handover.
        before = ancestors(graph, child)
        after = [parent, *ancestors(graph, parent)]
        count = 1 + len(descendants(graph, child))
        for cid in set(after) - set(before):
            limit = spawn_limit(members[cid])
            if limit is not None and len(descendants(graph, cid)) + count > limit:
                raise ValueError("変更先の担当数の上限を超えます")
        for cid in _payers(members, child, before) - _payers(members, child, after):
            if members[cid].agent.plugins.money_limit():
                raise ValueError("利用額に上限のあるチームからは移せません")

        await LocalChanges(engine).adopt(child, parent)
        return UserCommandResult()
