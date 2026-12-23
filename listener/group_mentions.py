"""Resolve mentions chosen by the agent against the exact DingTalk group."""
import re


MARKER = re.compile(r'<@([^<>\r\n]+)>')
OPEN_ID = re.compile(r'[^\s,<>]+')
NAME_FIELDS = ('name', 'memberEmpName', 'memberGroupNick', 'memberNick', 'nick')
RESERVED = {'all', '@all', '10', '所有人', '@所有人'}


def in_group(source):
    return source.get('channel') == 'mention' and source.get('conversation_kind') != 'direct'


def prepare(text, mentions, source, cfg, run_dws):
    if not in_group(source):
        raise ValueError('原生 @ 只适用于当前群聊中的文字消息。')
    if (not isinstance(mentions, list)
            or any(not isinstance(name, str) or not name.strip()
                   or name.strip().casefold() in RESERVED or re.search(r'[<>\r\n]', name) for name in mentions)):
        raise ValueError('mentions 须列出要 @ 的当前群成员姓名或 openDingTalkId。')
    markers = MARKER.findall(text)
    selections = list(dict.fromkeys(name.strip() for name in mentions))
    if set(markers) - set(selections):
        raise ValueError('正文中的 <@成员> 须与 mentions 中指定的成员一致。')

    cid = source['conversation_id']
    data = run_dws(['chat','+chat-members-list','--conversation-id',cid,'--member-types','user'], cfg, 20)
    members = data.get('users')
    if (not isinstance(members, list) or data.get('conversationId') != cid
            or data.get('complete') is not True or data.get('partial')
            or data.get('hasMore') or data.get('failedCount') or data.get('failures')):
        raise ValueError('当前群成员名单未完整核实，请调整 @ 后再发送。')

    by_id = {member['openDingtalkId']:member for member in members if isinstance(member, dict)
             and isinstance(member.get('openDingtalkId'), str) and OPEN_ID.fullmatch(member['openDingtalkId'])
             and member['openDingtalkId'].casefold() not in RESERVED}
    resolved = {}
    for selection in selections:
        matches = [selection] if selection in by_id else [
            member_id for member_id, member in by_id.items()
            if any(selection == member.get(field) for field in NAME_FIELDS)]
        if len(matches) != 1:
            raise ValueError(f'无法唯一核实当前群的 @对象「{selection}」，请使用准确姓名或 openDingTalkId。')
        member_id = matches[0]
        member = by_id[member_id]
        display = next((member[field] for field in NAME_FIELDS
                        if isinstance(member.get(field), str) and member[field].strip()), selection)
        resolved[selection] = (member_id, display)

    placed = {resolved[name][0] for name in markers}
    prefix = []
    for name, (member_id, _) in resolved.items():
        if member_id not in placed:
            prefix.append('<@'+name+'>')
            placed.add(member_id)
    if prefix:
        text = ' '.join(prefix) + ' ' + text
    wire = MARKER.sub(lambda hit: '<@'+resolved[hit[1]][0]+'>', text)
    display = MARKER.sub(lambda hit: '@'+resolved[hit[1]][1], text)
    return wire, display, list(dict.fromkeys(member_id for member_id, _ in resolved.values()))
