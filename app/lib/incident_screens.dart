import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'drone_client.dart';
import 'geo.dart';
import 'protocol.dart';
import 'server_address.dart';

/// 시각 표시: "15:04:09" (오늘이 아니면 "11-20 15:04:09")
String formatIncidentTime(DateTime? t, {DateTime? now}) {
  if (t == null) return '시각 모름';
  String two(int v) => v.toString().padLeft(2, '0');
  final hms = '${two(t.hour)}:${two(t.minute)}:${two(t.second)}';
  final n = now ?? DateTime.now();
  final sameDay = t.year == n.year && t.month == n.month && t.day == n.day;
  return sameDay ? hms : '${two(t.month)}-${two(t.day)} $hms';
}

/// 사건 위치의 위도·경도 문장. 서버 값이 없으면 지도 좌표로 계산한다.
String incidentLatLonText(DroneClient c, Incident i) {
  if (i.lat != null && i.lon != null) return LatLon(i.lat!, i.lon!).format();
  if (i.pos != null) return cmToLatLon(c.config, i.pos!).format();
  return '위치 모름';
}

/// 사건 목록 화면 (docs/api.md 3.6)
class IncidentListScreen extends StatelessWidget {
  const IncidentListScreen({super.key, required this.client});

  final DroneClient client;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: client,
      builder: (context, _) {
        final items = client.incidents;
        return Scaffold(
          appBar: AppBar(
            title: Text('사건 목록 (미확인 ${client.unackedCount})'),
            actions: [
              TextButton(
                key: const Key('btn-ack-all'),
                onPressed: client.unackedCount == 0 ? null : client.ackAll,
                child: const Text('모두 확인'),
              ),
            ],
          ),
          body: items.isEmpty
              ? const Center(
                  child: Text('받은 사건이 없습니다\n(서버를 다시 켜면 목록이 비워집니다)',
                      textAlign: TextAlign.center),
                )
              : ListView.separated(
                  itemCount: items.length,
                  separatorBuilder: (_, _) => const Divider(height: 1),
                  itemBuilder: (context, n) => _tile(context, items[n]),
                ),
        );
      },
    );
  }

  Widget _tile(BuildContext context, Incident i) {
    final acked = client.isAcked(i);
    return ListTile(
      key: Key('incident-${i.key}'),
      leading: Icon(
        acked ? Icons.check_circle : Icons.warning_amber_rounded,
        color: acked ? Colors.grey : Colors.red.shade700,
        size: 36,
      ),
      title: Text(
        '${formatIncidentTime(i.time)}  ${i.placeText}',
        style: TextStyle(fontWeight: acked ? FontWeight.normal : FontWeight.bold),
      ),
      subtitle: Text(
        '위경도 ${incidentLatLonText(client, i)}\n'
        '카메라 ${visionModeKo(i.mode)} · ${acked ? '확인함' : '미확인'}',
      ),
      isThreeLine: true,
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          ?detectionChip(i),
          const Icon(Icons.chevron_right),
        ],
      ),
      onTap: () => openIncidentDetail(context, client, i),
    );
  }
}

void openIncidentDetail(BuildContext context, DroneClient client, Incident i) {
  Navigator.of(context).push(MaterialPageRoute<void>(
    builder: (_) => IncidentDetailScreen(client: client, incident: i),
  ));
}

/// 사건 상세 화면: 사진(확대 가능), 위치, 판별 결과, 확인 표시
class IncidentDetailScreen extends StatelessWidget {
  const IncidentDetailScreen({super.key, required this.client, required this.incident});

  final DroneClient client;
  final Incident incident;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: client,
      builder: (context, _) {
        // 열어 둔 동안 판별 결과(incident_update)가 오면 최신 값으로 다시 그린다
        final i = client.incidentByKey(incident.key) ?? incident;
        final acked = client.isAcked(i);
        return Scaffold(
          appBar: AppBar(title: Text('사건 ${i.placeText}')),
          body: ListView(
            padding: const EdgeInsets.all(12),
            children: [
              _photo(context, i),
              const SizedBox(height: 4),
              const Text('사진을 누르면 크게 볼 수 있습니다 (두 손가락으로 확대)',
                  style: TextStyle(color: Colors.black54, fontSize: 12)),
              const SizedBox(height: 12),
              DetectionView(incident: i),
              const SizedBox(height: 12),
              _row('시각', formatIncidentTime(i.time)),
              _row('장소', i.placeText),
              _row('사진 위치',
                  i.pos == null ? '모름' : 'x ${i.pos!.dx.toStringAsFixed(1)}, y ${i.pos!.dy.toStringAsFixed(1)} cm'),
              _row('위도·경도', incidentLatLonText(client, i)),
              _row(
                  '드론 위치',
                  i.dronePos == null
                      ? '모름'
                      : 'x ${i.dronePos!.dx.toStringAsFixed(1)}, y ${i.dronePos!.dy.toStringAsFixed(1)} cm'
                          '${i.droneZCm == null ? '' : ', 고도 ${i.droneZCm!.toStringAsFixed(0)} cm'}'),
              _row('카메라', visionModeKo(i.mode)),
              _row('방식', incidentMethodKo(i.method)),
              // v0.11 16.3: 태그 옆 사진은 테두리로 잘랐는지, 테두리를 못 찾아 태그 위치로 잘랐는지
              if (i.cropSource != null || i.method == 'tag_photo')
                KeyedSubtree(
                  key: const Key('incident-crop-source'),
                  child: _row('잘라낸 기준', cropSourceKo(i.cropSource)),
                ),
              _row('사건 번호', i.id),
              const SizedBox(height: 16),
              SizedBox(
                height: 56,
                child: acked
                    ? OutlinedButton.icon(
                        key: const Key('btn-unack'),
                        onPressed: () => client.setAcked(i, false),
                        icon: const Icon(Icons.undo),
                        label: const Text('확인함 (누르면 미확인으로)'),
                      )
                    : FilledButton.icon(
                        key: const Key('btn-ack'),
                        style: FilledButton.styleFrom(
                          textStyle: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
                        ),
                        onPressed: () => client.setAcked(i, true),
                        icon: const Icon(Icons.check),
                        label: const Text('확인 완료로 표시'),
                      ),
              ),
            ],
          ),
        );
      },
    );
  }

  Uri? _photoUri(Incident i) {
    final ws = client.uri;
    final p = i.photoUrl;
    if (ws == null || p == null || p.isEmpty) return null;
    return ServerAddress.httpUrl(ws, p);
  }

  Widget _photo(BuildContext context, Incident i) {
    final uri = _photoUri(i);
    if (uri == null) return _noPhoto();
    final img = Image.network(
      uri.toString(),
      key: const Key('incident-photo'),
      fit: BoxFit.contain,
      filterQuality: FilterQuality.medium, // 작은 사진을 키워도 덜 뭉개지게
      loadingBuilder: (context, child, progress) => progress == null
          ? child
          : const Center(child: CircularProgressIndicator()),
      errorBuilder: (context, error, stack) => _noPhoto(),
    );
    return AspectRatio(
      aspectRatio: 4 / 3,
      child: GestureDetector(
        onTap: () => Navigator.of(context).push(MaterialPageRoute<void>(
          builder: (_) => _PhotoViewer(url: uri.toString()),
        )),
        child: Container(color: Colors.black, child: img),
      ),
    );
  }

  Widget _noPhoto() => Container(
        key: const Key('incident-no-photo'),
        height: 160,
        color: Colors.grey.shade300,
        alignment: Alignment.center,
        child: const Text('사진 없음\n(서버를 다시 켰다면 사진이 지워졌습니다)',
            textAlign: TextAlign.center),
      );

  Widget _row(String label, String value) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 3),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
                width: 88,
                child: Text(label, style: const TextStyle(color: Colors.black54))),
            Expanded(child: Text(value, style: const TextStyle(fontWeight: FontWeight.bold))),
          ],
        ),
      );
}

/// 이상 여부·긴급도에 맞는 색 (상세·목록·알림 공통)
Color detectionColor(Detection d) {
  if (d.isAbnormal != true) {
    return d.needsHumanReview == true ? Colors.orange.shade800 : Colors.green.shade700;
  }
  return switch (d.urgency) {
    'high' => Colors.red.shade800,
    'medium' => Colors.deepOrange.shade700,
    _ => Colors.orange.shade800,
  };
}

/// 판별 결과 한 줄 요약 (예: "이상 있음 · 화재 (fire)")
String detectionVerdictText(Detection d) {
  final verdict = switch (d.isAbnormal) {
    true => '이상 있음',
    false => '이상 없음',
    null => '이상 여부 모름',
  };
  return d.isAbnormal == true ? '$verdict · ${categoryKo(d.category)}' : verdict;
}

/// 사건 목록에 붙는 짧은 판별 표시. 판별 없음(`off`)이면 null.
Widget? detectionChip(Incident i) {
  final d = i.detection;
  final (String, Color)? chip = switch (i.detectionStatus) {
    'pending' => ('판별 중', Colors.blueGrey.shade600),
    'failed' => ('판별 실패', Colors.orange.shade800),
    'done' when d != null => (
        switch (d.isAbnormal) {
          true => '이상 · 긴급도 ${urgencyKo(d.urgency)}',
          false => '이상 없음',
          null => '판별 완료',
        },
        detectionColor(d),
      ),
    _ => null,
  };
  if (chip == null) return null;
  final (text, color) = chip;
  return Container(
    key: Key('incident-chip-${i.key}'),
    margin: const EdgeInsets.only(right: 4),
    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
    decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(12)),
    child: Text(text,
        style: const TextStyle(color: Colors.white, fontSize: 12, fontWeight: FontWeight.bold)),
  );
}

/// 사건 상세의 AI 판별 칸 (docs/api.md v0.9 3.5 `detection_status`):
/// 판별 중 / 결과 / 판별 실패(이유) / 판별 없음
class DetectionView extends StatelessWidget {
  const DetectionView({super.key, required this.incident});

  final Incident incident;

  static const _bold = TextStyle(fontSize: 16, fontWeight: FontWeight.bold);

  @override
  Widget build(BuildContext context) {
    final i = incident;
    if (i.isTagAlert && i.detectionStatus == 'off') {
      // v0.10 mode 3 경보 태그: AI 판별을 하지 않는 방식이라 판별 칸 대신 안내만 보인다
      return Container(
        key: const Key('tag-alert-info'),
        padding: const EdgeInsets.all(12),
        color: Colors.red.shade50,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
                '${i.tagId == null ? '경보 태그' : '경보 태그 ${i.tagId}번'}을 드론 카메라가 인식했습니다',
                style: _bold),
            const Text('출동·귀환 중이었다면 드론은 그 자리에서 멈춰 떠 있습니다 (다음 명령은 직접). '
                'AI 판별은 하지 않는 방식이니 사진을 직접 보고 판단하세요'),
          ],
        ),
      );
    }
    switch (i.detectionStatus) {
      case 'pending':
        return Container(
          key: const Key('detection-pending'),
          padding: const EdgeInsets.all(12),
          color: Colors.blueGrey.shade50,
          child: const Row(
            children: [
              SizedBox(width: 24, height: 24, child: CircularProgressIndicator(strokeWidth: 3)),
              SizedBox(width: 12),
              Expanded(child: Text('판별 중… AI가 사진을 보고 있습니다', style: _bold)),
            ],
          ),
        );
      case 'failed':
        return Container(
          key: const Key('detection-failed'),
          padding: const EdgeInsets.all(12),
          color: Colors.orange.shade100,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('판별 실패: ${i.detectionError ?? '이유 모름'}', style: _bold),
              const Text('사진을 직접 보고 판단하세요'),
            ],
          ),
        );
    }
    final d = i.detection;
    if (d == null) {
      return Container(
        key: const Key('detection-none'),
        padding: const EdgeInsets.all(12),
        color: Colors.amber.shade100,
        child: const Text('판별 없음 — 확인 필요 (AI 판별 꺼짐): 사진을 직접 보고 판단하세요',
            style: _bold),
      );
    }
    final color = detectionColor(d);
    Widget row(String label, String value, {Key? key}) => Padding(
          key: key,
          padding: const EdgeInsets.only(top: 3),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              SizedBox(
                  width: 72, child: Text(label, style: const TextStyle(color: Colors.black54))),
              Expanded(child: Text(value)),
            ],
          ),
        );
    return Container(
      key: const Key('detection'),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        border: Border(left: BorderSide(color: color, width: 6)),
      ),
      padding: const EdgeInsets.all(12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'AI 판별: ${switch (d.isAbnormal) {
              true => '이상 있음',
              false => '이상 없음',
              null => '이상 여부 모름',
            }}',
            key: const Key('detection-verdict'),
            style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold, color: color),
          ),
          if (d.needsHumanReview == true)
            Container(
              key: const Key('detection-review'),
              margin: const EdgeInsets.only(top: 4),
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
              color: Colors.orange.shade800,
              child: const Text('사람 확인 필요',
                  style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold)),
            ),
          const SizedBox(height: 4),
          row('종류', categoryKo(d.category)),
          row('긴급도', urgencyKo(d.urgency), key: const Key('detection-urgency')),
          row('사진 상태', imageQualityKo(d.imageQuality)),
          if (d.description != null && d.description!.isNotEmpty) row('설명', d.description!),
          if (d.observations != null && d.observations!.isNotEmpty)
            row('관찰 내용', d.observations!),
          if (d.model != null)
            row('모델', d.model == 'fake' ? 'fake (시험용 가짜 결과)' : d.model!),
        ],
      ),
    );
  }
}

/// 사진 전체 화면 (확대·이동)
class _PhotoViewer extends StatelessWidget {
  const _PhotoViewer({required this.url});

  final String url;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(title: const Text('사건 사진')),
      body: InteractiveViewer(
        maxScale: 10,
        child: Center(
          child: Image.network(
            url,
            fit: BoxFit.contain,
            width: double.infinity,
            height: double.infinity,
            filterQuality: FilterQuality.medium,
            errorBuilder: (context, error, stack) => const Text('사진 없음',
                style: TextStyle(color: Colors.white70)),
          ),
        ),
      ),
    );
  }
}

/// 새 사건, 그리고 (v0.9) AI 판별 결과가 오면 어느 화면에서든 위쪽에 크게 알리고 진동한다.
/// `MaterialApp.builder`에서 모든 화면을 감싼다. 두 알림은 위아래로 함께 보일 수 있다.
class IncidentAlertOverlay extends StatefulWidget {
  const IncidentAlertOverlay({
    super.key,
    required this.client,
    required this.navigatorKey,
    required this.child,
  });

  final DroneClient client;
  final GlobalKey<NavigatorState> navigatorKey;
  final Widget child;

  @override
  State<IncidentAlertOverlay> createState() => _IncidentAlertOverlayState();
}

class _IncidentAlertOverlayState extends State<IncidentAlertOverlay> {
  StreamSubscription<Incident>? _sub;
  StreamSubscription<Incident>? _resultSub;

  /// 새 사건 알림
  Incident? _shown;
  Timer? _timer;

  /// 판별 결과 알림 (v0.9)
  Incident? _result;
  Timer? _resultTimer;

  static const showFor = Duration(seconds: 10);

  /// 판별 결과는 설명을 읽을 시간이 필요해 조금 더 길게 보여 준다
  static const resultShowFor = Duration(seconds: 15);

  @override
  void initState() {
    super.initState();
    _sub = widget.client.newIncidents.listen(_onIncident);
    _resultSub = widget.client.detectionResults.listen(_onResult);
  }

  @override
  void dispose() {
    _sub?.cancel();
    _resultSub?.cancel();
    _timer?.cancel();
    _resultTimer?.cancel();
    super.dispose();
  }

  void _buzz() {
    // 진동·알림음 (지원하지 않는 기기·브라우저에서는 조용히 무시)
    HapticFeedback.vibrate().catchError((_) {});
    SystemSound.play(SystemSoundType.alert).catchError((_) {});
  }

  void _onIncident(Incident i) {
    _buzz();
    _timer?.cancel();
    setState(() => _shown = i);
    _timer = Timer(showFor, () {
      if (mounted) setState(() => _shown = null);
    });
  }

  void _onResult(Incident i) {
    _buzz();
    _resultTimer?.cancel();
    setState(() {
      _result = i;
      // 같은 사건의 "새 사건" 알림은 결과 알림이 대신한다
      if (_shown?.key == i.key) {
        _shown = null;
        _timer?.cancel();
      }
    });
    _resultTimer = Timer(resultShowFor, () {
      if (mounted) setState(() => _result = null);
    });
  }

  void _openDetail(Incident i) {
    final nav = widget.navigatorKey.currentState;
    if (nav != null) {
      nav.push(MaterialPageRoute<void>(
        builder: (_) => IncidentDetailScreen(client: widget.client, incident: i),
      ));
    }
  }

  @override
  Widget build(BuildContext context) {
    final i = _shown;
    final r = _result;
    return Stack(
      children: [
        widget.child,
        if (i != null || r != null)
          Positioned(
            left: 8,
            right: 8,
            top: 0,
            child: SafeArea(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (i != null)
                    _alertBox(
                      key: const Key('incident-alert'),
                      closeKey: const Key('incident-alert-close'),
                      color: Colors.red.shade700,
                      icon: Icons.notification_important,
                      title: '새 사건: ${i.placeText}',
                      lines: [
                        '${formatIncidentTime(i.time)} · ${visionModeKo(i.mode)} · 눌러서 사진 보기'
                            '${i.detectionPending ? ' · AI 판별 중' : ''}',
                      ],
                      onTap: () {
                        setState(() => _shown = null);
                        _openDetail(i);
                      },
                      onClose: () => setState(() => _shown = null),
                    ),
                  if (i != null && r != null) const SizedBox(height: 6),
                  if (r != null) _resultBox(r),
                ],
              ),
            ),
          ),
      ],
    );
  }

  Widget _resultBox(Incident r) {
    void open() {
      setState(() => _result = null);
      _openDetail(r);
    }

    void close() => setState(() => _result = null);
    const key = Key('detection-alert');
    const closeKey = Key('detection-alert-close');
    final d = r.detection;
    if (d == null || r.detectionStatus == 'failed') {
      return _alertBox(
        key: key,
        closeKey: closeKey,
        color: Colors.orange.shade800,
        icon: Icons.error_outline,
        title: '판별 실패: ${r.placeText}',
        lines: [r.detectionError ?? '이유 모름', '눌러서 사진 직접 보기'],
        onTap: open,
        onClose: close,
      );
    }
    return _alertBox(
      key: key,
      closeKey: closeKey,
      color: detectionColor(d),
      icon: d.isAbnormal == true ? Icons.local_fire_department : Icons.verified,
      title: 'AI 판별: ${detectionVerdictText(d)}',
      lines: [
        '긴급도 ${urgencyKo(d.urgency)}'
            '${d.needsHumanReview == true ? ' · 사람 확인 필요' : ''}'
            ' · ${formatIncidentTime(r.time)}',
        if (d.description != null && d.description!.isNotEmpty) d.description!,
      ],
      onTap: open,
      onClose: close,
    );
  }

  Widget _alertBox({
    required Key key,
    required Key closeKey,
    required Color color,
    required IconData icon,
    required String title,
    required List<String> lines,
    required VoidCallback onTap,
    required VoidCallback onClose,
  }) {
    return Material(
      key: key,
      color: color,
      elevation: 8,
      borderRadius: BorderRadius.circular(10),
      child: InkWell(
        borderRadius: BorderRadius.circular(10),
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Row(
            children: [
              Icon(icon, color: Colors.white, size: 40),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(title,
                        style: const TextStyle(
                            color: Colors.white, fontSize: 18, fontWeight: FontWeight.bold)),
                    for (final l in lines)
                      Text(l,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(color: Colors.white70)),
                  ],
                ),
              ),
              // 이 알림은 Navigator 바깥에 있어 Tooltip(=IconButton)을 쓸 수 없다
              InkResponse(
                key: closeKey,
                onTap: onClose,
                child: const Padding(
                  padding: EdgeInsets.all(8),
                  child: Icon(Icons.close, color: Colors.white),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
