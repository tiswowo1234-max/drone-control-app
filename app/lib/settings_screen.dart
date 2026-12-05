import 'package:flutter/material.dart';

import 'drone_client.dart';
import 'protocol.dart';
import 'server_address.dart';

/// 설정 화면 (지도 화면 오른쪽 위 톱니바퀴):
/// - 서버 주소
/// - 사건 경보 모드 중 하나 고르기 (docs/api.md v0.10 15장, v0.11 16장 mode 4)
class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key, required this.client});

  final DroneClient client;

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  DroneClient get _c => widget.client;

  /// 경보 모드 전환 명령을 보내고 응답을 기다리는 중
  bool _sending = false;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: _c,
      builder: (context, _) {
        return Scaffold(
          appBar: AppBar(title: const Text('설정')),
          body: ListView(
            children: [
              _header('서버'),
              ListTile(
                key: const Key('settings-server'),
                leading: const Icon(Icons.dns),
                title: const Text('서버 주소'),
                subtitle: Text(_c.uri?.toString() ?? '주소 없음'),
                trailing: const Icon(Icons.edit),
                onTap: () => editServerAddress(context, _c),
              ),
              const Divider(),
              _header('사건 경보 모드'),
              ..._incidentModeSection(),
            ],
          ),
        );
      },
    );
  }

  Widget _header(String text) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
        child: Text(text,
            style: TextStyle(
                fontSize: 15,
                fontWeight: FontWeight.bold,
                color: Theme.of(context).colorScheme.primary)),
      );

  List<Widget> _incidentModeSection() {
    final config = _c.config;
    final st = _c.state;
    final current = st?.incidentMode;
    // 바꿀 수 없는 이유 (null이면 바꿀 수 있음)
    final String? blocked;
    if (!_c.online) {
      blocked = '서버에 연결되어 있지 않습니다';
    } else if (st == null) {
      blocked = '드론 상태를 기다리는 중';
    } else if (current == null) {
      blocked = '서버가 이 기능을 지원하지 않습니다 (서버를 v0.10 이상으로 업데이트하세요)';
    } else if (!st.canSwitchIncidentMode) {
      blocked = '${modeKo(st.mode)}에는 바꿀 수 없습니다 — 정지(호버링)나 착지 후 바꾸세요';
    } else if (_sending) {
      blocked = '전환 명령 보내는 중…';
    } else {
      blocked = null;
    }
    final tagIds = [for (final t in config.alertTags) t.id];
    final tagPhoto = config.tagPhoto;

    return [
      const Padding(
        padding: EdgeInsets.fromLTRB(16, 0, 16, 4),
        child: Text('드론이 무엇을 보면 사건으로 알릴지 고릅니다. 하나만 켜집니다.',
            style: TextStyle(color: Colors.black54)),
      ),
      for (final m in config.incidentModes)
        () {
          // v0.11 mode 4: 서버가 사진 자리(config.tag_photo)를 안 보내면 고를 수 없다
          final unavailable = m == 'tag_photo' && tagPhoto == null;
          final canTap = blocked == null && m != current && !unavailable;
          return ListTile(
            key: Key('incident-mode-$m'),
            enabled: canTap || m == current,
            selected: m == current,
            leading: Icon(m == current ? Icons.radio_button_checked : Icons.radio_button_unchecked),
            title: Text(incidentModeTitle(m, tagIds),
                style: const TextStyle(fontWeight: FontWeight.bold)),
            subtitle: Text(unavailable
                ? '서버가 사진 위치를 보내지 않아 고를 수 없습니다 '
                    '(기준 태그가 태그 지도에 없거나, 서버가 v0.11 이전)'
                : incidentModeHelp(m, anchorTagId: tagPhoto?.anchorTagId)),
            isThreeLine: true,
            onTap: canTap ? () => _setMode(m) : null,
          );
        }(),
      if (blocked != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
          child: Text(blocked,
              key: const Key('incident-mode-blocked'),
              style: TextStyle(color: Colors.orange.shade900, fontWeight: FontWeight.bold)),
        ),
    ];
  }

  Future<void> _setMode(String mode) async {
    setState(() => _sending = true);
    final r = await _c.setIncidentMode(mode);
    if (!mounted) return;
    setState(() => _sending = false);
    final name = '경보 모드 전환(${incidentModeShort(mode)})';
    final String text;
    if (r.ok) {
      text = '$name 명령을 보냈습니다';
    } else if (r.error == 'BUSY') {
      text = '$name 실패: ${r.message ?? '착지 상태나 호버링 중에만 바꿀 수 있습니다'}';
    } else {
      text = '$name 실패: ${r.koreanMessage}';
    }
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(SnackBar(
        key: const Key('settings-result'),
        content: Text(text),
        backgroundColor: r.ok ? Colors.green.shade800 : Colors.red.shade800,
      ));
  }
}

/// 서버 주소 입력 대화상자. 저장하면 그 주소로 다시 연결한다.
Future<void> editServerAddress(BuildContext context, DroneClient client) async {
  final ctl = TextEditingController(text: client.uri?.toString() ?? ServerAddress.defaultUrl);
  String? error;
  final url = await showDialog<String>(
    context: context,
    builder: (ctx) => StatefulBuilder(
      builder: (ctx, setLocal) => AlertDialog(
        title: const Text('서버 주소'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('중계 서버를 실행한 PC(또는 라즈베리파이)의 IP를 넣으세요.\n'
                '예: 192.168.0.10  →  ws://192.168.0.10:8000/ws\n'
                'PC 브라우저에서 같은 PC의 서버에 붙을 때는 127.0.0.1'),
            const SizedBox(height: 12),
            TextField(
              key: const Key('server-url-field'),
              controller: ctl,
              autofocus: true,
              keyboardType: TextInputType.url,
              decoration: InputDecoration(
                border: const OutlineInputBorder(),
                errorText: error,
              ),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => ctl.text = ServerAddress.defaultUrl,
            child: const Text('기본값'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('취소'),
          ),
          FilledButton(
            key: const Key('server-url-save'),
            onPressed: () {
              final u = ServerAddress.normalize(ctl.text);
              if (u == null) {
                setLocal(() => error = '주소 형식이 올바르지 않습니다');
              } else {
                Navigator.pop(ctx, u);
              }
            },
            child: const Text('저장 후 연결'),
          ),
        ],
      ),
    ),
  );
  if (url == null) return;
  await ServerAddress.save(url);
  client.connect(Uri.parse(url));
}
