import 'dart:async';

import 'package:flutter/material.dart';

import 'car_panel.dart';
import 'config.dart';
import 'drone_client.dart';
import 'geo.dart';
import 'incident_screens.dart';
import 'map_view.dart';
import 'protocol.dart';
import 'safety.dart';
import 'settings_screen.dart';
import 'video_screen.dart';

/// 메인 화면: 지도 + 드론 상태 + 출동 + 제어 버튼
class MapScreen extends StatefulWidget {
  const MapScreen({super.key, required this.client, this.videoConnector});

  final DroneClient client;

  /// 실시간 영상 연결 (테스트용, null이면 실제 WebSocket)
  final LinkConnector? videoConnector;

  @override
  State<MapScreen> createState() => _MapScreenState();
}

class _MapScreenState extends State<MapScreen> {
  DroneClient get _c => widget.client;

  /// 출동 목표 마커 위치 (cm). null이면 출동 모드가 아님.
  Offset? _marker;

  /// 마커를 슬롯 중심에 놓았으면 그 슬롯 (마커를 옮기면 null)
  PhotoSlot? _markerSlot;

  /// 명령을 보내고 응답을 기다리는 중
  bool _sending = false;

  /// 위치 추적 카메라 전환 명령을 보내고 응답을 기다리는 중
  bool _switchingMode = false;

  /// (v0.11) '사진 확인' 명령을 보내고 응답을 기다리는 중
  bool _photoChecking = false;

  /// 차(UGV) 조종 모드 (v0.8). 켜면 지도를 눌러 차 경로점을 찍고, 아래에 차 조종 패널이 보인다.
  bool _carMode = false;

  /// 차 경로점 (cm, 출발 위치 제외). 바꿀 때마다 새 목록을 만든다 (지도 다시 그리기).
  List<Offset> _carDraft = const [];

  StreamSubscription<DroneEvent>? _eventSub;

  @override
  void initState() {
    super.initState();
    _eventSub = _c.events.listen(_showEvent);
  }

  @override
  void dispose() {
    _eventSub?.cancel();
    _noticeTimer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: _c,
      builder: (context, _) {
        final config = _c.config;
        final st = _c.state;
        final markerIssue = _marker == null ? null : checkTarget(config, _marker!);
        // 서버가 차 기능을 끈 채로 다시 연결되면 차 모드도 끈다
        final carMode = _carMode && config.car != null;
        // v0.10 15장: 사건 경보 모드에 따라 지도에 슬롯(mode 2)·경보 태그(mode 3)·태그 옆 사진(mode 4, v0.11)을 그린다
        final incidentMode = effectiveIncidentMode(config, st);
        return Scaffold(
          appBar: AppBar(
            title: const Text('캠퍼스 경비 드론'),
            backgroundColor: Theme.of(context).colorScheme.inversePrimary,
            actions: [
              if (config.car != null)
                IconButton(
                  key: const Key('btn-car-mode'),
                  tooltip: _carMode ? '드론 조종으로 돌아가기' : '차(UGV) 조종',
                  isSelected: _carMode,
                  icon: const Icon(Icons.local_police_outlined),
                  selectedIcon: const Icon(Icons.local_police),
                  onPressed: () => setState(() {
                    _carMode = !_carMode;
                    _marker = null; // 드론 출동 마커와 차 경로점이 섞이지 않게
                    _markerSlot = null;
                  }),
                ),
              IconButton(
                key: const Key('btn-video'),
                tooltip: '드론 카메라 실시간 영상',
                icon: const Icon(Icons.videocam),
                onPressed: _openVideo,
              ),
              IconButton(
                key: const Key('btn-incidents'),
                tooltip: '사건 목록',
                onPressed: _openIncidents,
                icon: Badge(
                  key: const Key('incident-badge'),
                  isLabelVisible: _c.unackedCount > 0,
                  label: Text('${_c.unackedCount}'),
                  child: const Icon(Icons.notifications),
                ),
              ),
              IconButton(
                key: const Key('btn-settings'),
                tooltip: '설정 (서버 주소·사건 경보 모드)',
                icon: const Icon(Icons.settings),
                onPressed: _openSettings,
              ),
            ],
          ),
          body: SafeArea(
            child: Column(
              children: [
                _banner(st, config, incidentMode),
                Expanded(
                  child: Stack(
                    children: [
                      Positioned.fill(
                        child: MapView(
                          config: config,
                          state: st,
                          droneFresh: _c.online,
                          marker: _marker,
                          markerOk: markerIssue == null,
                          onMarkerMoved: (_marker == null || carMode)
                              ? null
                              : (cm) => setState(() {
                                    _marker = cm;
                                    _markerSlot = null;
                                  }),
                          showSlots: incidentMode == 'slot',
                          alertTags: incidentMode == 'tag' ? config.alertTags : const [],
                          tagPhoto: incidentMode == 'tag_photo' ? config.tagPhoto : null,
                          onSlotTap: (_sending || carMode || incidentMode != 'slot')
                              ? null
                              : _dispatchToSlot,
                          car: st?.car,
                          carDraft: carMode ? _carDraft : const [],
                          onMapTap: carMode ? (cm) => _addCarPoint(config, cm) : null,
                          incidents: _c.incidents,
                          isIncidentAcked: _c.isAcked,
                          onIncidentTap: (i) => openIncidentDetail(context, _c, i),
                        ),
                      ),
                      // v0.10: 지금 사건 경보 모드 (지도 왼쪽 아래, 누르면 설정 화면)
                      Positioned(
                        left: 8,
                        bottom: 8,
                        child: _incidentModeChip(st, incidentMode),
                      ),
                      // 알림은 지도 위쪽에 띄운다 (아래쪽 제어 버튼을 가리지 않도록)
                      if (_notice != null)
                        Positioned(
                          left: 8,
                          right: 8,
                          top: 8,
                          child: _noticeBox(_notice!),
                        ),
                    ],
                  ),
                ),
                _statusPanel(config, st),
                if (carMode)
                  CarPanel(
                    client: _c,
                    config: config.car!,
                    car: st?.car,
                    draft: _carDraft,
                    onUndo: () => setState(() =>
                        _carDraft = _carDraft.sublist(0, _carDraft.length - 1)),
                    onClear: () => setState(() => _carDraft = const []),
                    onRouteSent: () => setState(() => _carDraft = const []),
                    onResult: _showResult,
                    droneFlying: st?.flying ?? false,
                    droneMode: st?.mode ?? 'idle',
                  )
                else ...[
                  if (config.visionModes.isNotEmpty) _visionPanel(config, st),
                  if (_marker != null)
                    _dispatchPanel(config, st, markerIssue, incidentMode)
                  else
                    _mainButtons(config, st, incidentMode),
                ],
                _controlButtons(config, st),
              ],
            ),
          ),
        );
      },
    );
  }

  // ---------------------------------------------------------------- 경고 배너

  Widget _banner(DroneState? st, AppConfig config, String incidentMode) {
    if (!_c.online) {
      final connecting = _c.status == LinkStatus.connecting;
      return _bannerBox(
        key: const Key('offline-banner'),
        color: Colors.red.shade700,
        icon: Icons.wifi_off,
        title: connecting ? '서버에 연결하는 중…' : '서버 연결 끊김 — 자동 재연결 중',
        detail: '${_c.uri ?? '주소 없음'}'
            '${_c.lastError != null ? '\n${_c.lastError}' : ''}',
      );
    }
    if (st != null && !st.connected) {
      return _bannerBox(
        key: const Key('drone-offline-banner'),
        color: Colors.orange.shade800,
        icon: Icons.link_off,
        title: '드론(시뮬레이터)이 연결되어 있지 않습니다',
        detail: '서버는 연결됨. 드론 전원·Wi-Fi 또는 시뮬레이터 실행을 확인하세요.',
      );
    }
    if (st != null && st.mode == 'inspecting') {
      // v0.9 14장: 출동 중 검은 테두리 사진을 발견해 멈추고 정렬·하강·촬영하는 중
      // v0.11 16장: mode 4 '사진 확인' 버튼 → 태그 옆 고정 사진으로 날아가 정렬·촬영하는 중
      final anchor = config.tagPhoto?.anchorTagId;
      return _bannerBox(
        key: const Key('inspecting-banner'),
        color: Colors.purple.shade700,
        icon: Icons.center_focus_strong,
        title: incidentMode == 'tag_photo'
            ? '사진 확인 중 — ${anchor == null ? '태그' : '$anchor번 태그'} 옆 사진으로 가서 정렬·촬영'
            : '사진 확인 중 — 검은 테두리 사진 위에서 정렬·촬영',
        detail: '끝나면 비행 고도로 올라가 호버링합니다. 멈추려면 정지 버튼.',
      );
    }
    return const SizedBox.shrink();
  }

  Widget _bannerBox({
    required Key key,
    required Color color,
    required IconData icon,
    required String title,
    required String detail,
  }) {
    return Container(
      key: key,
      width: double.infinity,
      color: color,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      child: Row(
        children: [
          Icon(icon, color: Colors.white, size: 32),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(title,
                    style: const TextStyle(
                        color: Colors.white, fontSize: 18, fontWeight: FontWeight.bold)),
                Text(detail,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: Colors.white70, fontSize: 12)),
              ],
            ),
          ),
        ],
      ),
    );
  }

  // ---------------------------------------------------------------- 상태 패널

  Widget _statusPanel(AppConfig config, DroneState? st) {
    final pos = st?.pos;
    final bat = st?.batteryPct;
    final batLow = bat != null && bat < config.limits.minBatteryPct;
    final backend = switch (config.backend) {
      'sim' => '시뮬레이터',
      'real' => '실제 드론',
      'mock' => '가짜 드론(mock)',
      _ => '-',
    };
    final serverText = switch (_c.status) {
      LinkStatus.online => '연결됨',
      LinkStatus.connecting => '연결 중',
      LinkStatus.offline => '끊김',
    };
    final stale = !_c.online && st != null; // 끊긴 뒤 남아 있는 마지막 값

    final items = <(String, String, Color?)>[
      ('서버', serverText, _c.online ? Colors.green.shade800 : Colors.red),
      ('드론', st == null ? '-' : (st.connected ? '연결됨' : '끊김'),
          st?.connected == true ? Colors.green.shade800 : Colors.red),
      ('모드', st == null ? '-' : modeKo(st.mode),
          st?.mode == 'inspecting' ? Colors.purple.shade700 : null),
      (
        '위치',
        pos == null
            ? '위치 모름'
            : 'x ${pos.xCm.toStringAsFixed(0)}, y ${pos.yCm.toStringAsFixed(0)} cm',
        pos == null ? Colors.red : null
      ),
      // 측정값(카메라 등)은 초록, 추정값은 주황 → 카메라가 끊겨 추정값으로 바뀌면 바로 보인다
      (
        '위치 출처',
        // 카메라로 위치를 잡는 중이면 어느 카메라인지도 보여 준다 (성능 비교용)
        st?.posSource == 'vision' && st?.vision?.mode != null
            ? '${posSourceKo(st!.posSource)}·${visionModeShort(st.vision!.mode)}'
            : posSourceKo(st?.posSource),
        st?.posSource == null
            ? null
            : (posSourceMeasured(st!.posSource)
                ? Colors.green.shade800
                : Colors.orange.shade900)
      ),
      ('고도', pos == null ? '-' : '${pos.zCm.toStringAsFixed(0)} cm', null),
      ('배터리', bat == null ? '-' : '${bat.toStringAsFixed(0)}%', batLow ? Colors.red : null),
      ('백엔드', backend, null),
    ];

    return Container(
      key: const Key('status-panel'),
      width: double.infinity,
      color: stale ? Colors.grey.shade300 : Colors.grey.shade100,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
      child: Wrap(
        spacing: 14,
        runSpacing: 2,
        children: [
          for (final (label, value, color) in items)
            Text.rich(TextSpan(children: [
              TextSpan(text: '$label ', style: const TextStyle(color: Colors.black54)),
              TextSpan(
                text: value,
                style: TextStyle(fontWeight: FontWeight.bold, color: color),
              ),
            ])),
          if (stale)
            const Text('(마지막으로 받은 값)', style: TextStyle(color: Colors.black54)),
        ],
      ),
    );
  }

  /// 사건 경보 모드 표시 (v0.10 15장). 이전 서버면 서버가 정한 방식이라 '(서버)'를 붙인다.
  Widget _incidentModeChip(DroneState? st, String incidentMode) {
    final color = switch (incidentMode) {
      'slot' => Colors.indigo.shade700,
      'tag' => Colors.red.shade700,
      'tag_photo' => Colors.brown.shade700,
      _ => Colors.purple.shade700,
    };
    return Material(
      key: const Key('incident-mode-status'),
      color: color.withValues(alpha: 0.9),
      borderRadius: BorderRadius.circular(16),
      elevation: 2,
      child: InkWell(
        borderRadius: BorderRadius.circular(16),
        onTap: _openSettings,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.notifications_active, color: Colors.white, size: 16),
              const SizedBox(width: 4),
              Text(
                '경보 ${incidentModeShort(incidentMode)}${st?.incidentMode == null ? ' (서버)' : ''}',
                style: const TextStyle(
                    color: Colors.white, fontSize: 13, fontWeight: FontWeight.bold),
              ),
            ],
          ),
        ),
      ),
    );
  }

  // ---------------------------------------------------------------- 출동

  Widget _mainButtons(AppConfig config, DroneState? st, String incidentMode) {
    // v0.11 16.2: mode 4면 '사진 확인' 버튼을 출동 옆에 단다
    final photoMode = incidentMode == 'tag_photo';
    final photoBlocked = photoMode ? _photoCheckBlocked(config, st) : null;
    return Padding(
      padding: const EdgeInsets.fromLTRB(8, 8, 8, 0),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: _bigButton(
                  key: const Key('btn-dispatch'),
                  label: '출동',
                  icon: Icons.flight_takeoff,
                  color: Colors.indigo,
                  onPressed: () => setState(() {
                    _marker = Offset(config.mapWidthCm / 2, config.mapHeightCm / 2);
                    _markerSlot = null;
                  }),
                ),
              ),
              const SizedBox(width: 8),
              if (photoMode) ...[
                Expanded(
                  child: _bigButton(
                    key: const Key('btn-photo-check'),
                    label: _photoChecking
                        ? '전송 중…'
                        : (st?.mode == 'inspecting' ? '사진 확인 중' : '사진 확인'),
                    icon: Icons.center_focus_strong,
                    color: Colors.brown.shade700,
                    onPressed: photoBlocked == null ? () => _photoCheck(config, st!) : null,
                  ),
                ),
                const SizedBox(width: 8),
              ],
              _emergencyButton(),
            ],
          ),
          if (photoBlocked != null)
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Text('사진 확인: $photoBlocked',
                  key: const Key('photo-check-blocked'),
                  style: const TextStyle(color: Colors.black54, fontSize: 12)),
            ),
        ],
      ),
    );
  }

  /// '사진 확인'을 누를 수 없는 이유 (null이면 누를 수 있음). 서버가 거부할 상태를 미리 막는다 (최종 검사는 서버).
  String? _photoCheckBlocked(AppConfig config, DroneState? st) {
    if (!_c.online) return '서버에 연결되어 있지 않습니다';
    if (st == null) return '드론 상태를 기다리는 중';
    if (!st.connected) return '드론이 연결되어 있지 않습니다';
    if (config.tagPhoto == null) return '서버가 사진 위치를 보내지 않았습니다';
    if (_photoChecking) return '명령 보내는 중…';
    if (!st.canPhotoCheck) {
      return st.mode == 'inspecting'
          ? '이미 사진을 확인하는 중입니다 (멈추려면 정지)'
          : '${modeKo(st.mode)}에는 누를 수 없습니다';
    }
    return null;
  }

  Future<void> _photoCheck(AppConfig config, DroneState st) async {
    // 배터리 등은 출동과 같은 사전 검사 (서버도 다시 검사)
    final notReady = checkDispatchReady(
      config: config,
      serverOnline: _c.online,
      droneConnected: st.connected,
      batteryPct: st.batteryPct,
    );
    if (notReady != null) {
      _snack('사진 확인을 할 수 없습니다: $notReady', Colors.red.shade700);
      return;
    }
    setState(() => _photoChecking = true);
    final r = await _c.photoCheck();
    if (!mounted) return;
    setState(() => _photoChecking = false);
    if (!r.ok && (r.error == 'BAD_REQUEST' || r.error == 'BUSY') && (r.message ?? '').isNotEmpty) {
      // 서버 문장이 더 구체적이다 (예: "설정에서 mode 4를 고르세요")
      _snack('사진 확인 실패: ${r.message}', Colors.red.shade800);
    } else {
      _showResult('사진 확인', r);
    }
  }

  Widget _emergencyButton() {
    return SizedBox(
      height: 56,
      child: OutlinedButton.icon(
        key: const Key('btn-emergency'),
        style: OutlinedButton.styleFrom(
          foregroundColor: Colors.red.shade800,
          side: BorderSide(color: Colors.red.shade800, width: 2),
        ),
        onPressed: _confirmEmergency,
        icon: const Icon(Icons.dangerous),
        label: const Text('비상 정지'),
      ),
    );
  }

  Widget _dispatchPanel(
      AppConfig config, DroneState? st, TargetIssue? issue, String incidentMode) {
    final m = _marker!;
    final ll = cmToLatLon(config, m);
    final notReady = checkDispatchReady(
      config: config,
      serverOnline: _c.online,
      droneConnected: st?.connected ?? false,
      batteryPct: st?.batteryPct,
    );
    final problem = issue?.message ?? notReady;
    return Container(
      key: const Key('dispatch-panel'),
      color: problem == null ? Colors.green.shade50 : Colors.red.shade50,
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
              // 안내 문장은 사건 경보 모드(v0.10 15장)에 맞춘다
              switch (incidentMode) {
                'slot' when _markerSlot != null =>
                  '사진 슬롯 ${_markerSlot!.name} — 마커를 끌어 조정할 수 있습니다',
                'slot' => '마커를 끌거나 지도를 눌러 목표 지점을 정하세요 (보라색 S1~S4 = 사진 슬롯, '
                    '누르면 그 슬롯으로 출동)',
                'tag' => '마커를 끌거나 지도를 눌러 목표를 정하세요. '
                    '가는 길에 경보 태그(빨간 마름모)가 보이면 멈춰서 알립니다',
                // v0.11 mode 4: 출동 중에는 사진을 찾지 않는다. 사진은 '사진 확인' 버튼으로만
                'tag_photo' => '마커를 끌거나 지도를 눌러 목표를 정하세요. '
                    '태그 옆 사진(검은 사각형)은 출동이 아니라 [사진 확인] 버튼으로 확인합니다',
                // v0.9 검은 테두리 사진 방식: 가는 길에 사진을 보면 서버가 알아서 멈춘다
                _ => '마커를 끌거나 지도를 눌러 사진 쪽으로 목표를 정하세요. '
                    '가는 길에 검은 테두리 사진이 보이면 멈춰서 사진을 찍습니다',
              },
              key: const Key('dispatch-hint'),
              style: const TextStyle(color: Colors.black54)),
          Text(
            '목표: x ${m.dx.toStringAsFixed(1)} cm, y ${m.dy.toStringAsFixed(1)} cm',
            key: const Key('marker-coords'),
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
          ),
          Text('위도·경도(참고): ${ll.format()}',
              style: const TextStyle(color: Colors.black87)),
          if (problem != null)
            Text('⚠ $problem',
                key: const Key('dispatch-problem'),
                style: TextStyle(
                    color: Colors.red.shade800, fontWeight: FontWeight.bold)),
          const SizedBox(height: 6),
          Row(
            children: [
              Expanded(
                child: _bigButton(
                  key: const Key('btn-cancel'),
                  label: '취소',
                  icon: Icons.close,
                  color: Colors.grey.shade700,
                  onPressed: _sending
                      ? null
                      : () => setState(() {
                            _marker = null;
                            _markerSlot = null;
                          }),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                flex: 2,
                child: _bigButton(
                  key: const Key('btn-confirm'),
                  label: _sending ? '전송 중…' : '확인 (이 지점으로 비행)',
                  icon: Icons.check,
                  color: Colors.green.shade700,
                  onPressed: (problem != null || _sending) ? null : _confirmDispatch,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Future<void> _confirmDispatch() async {
    final m = _marker;
    if (m == null) return;
    setState(() => _sending = true);
    final r = await _c.goto(
      double.parse(m.dx.toStringAsFixed(1)),
      double.parse(m.dy.toStringAsFixed(1)),
    );
    if (!mounted) return;
    setState(() {
      _sending = false;
      if (r.ok) {
        _marker = null; // 성공하면 출동 모드 종료, 실패하면 마커 유지
        _markerSlot = null;
      }
    });
    _showResult('출동', r);
  }

  /// 사진 슬롯을 누름 → 슬롯 중심에 출동 목표 마커 (이후 흐름은 일반 출동과 같다)
  void _dispatchToSlot(PhotoSlot slot) {
    setState(() {
      _marker = slot.center;
      _markerSlot = slot;
    });
  }

  // ---------------------------------------------------------------- 차 경로점 (v0.8)

  void _addCarPoint(AppConfig config, Offset cm) {
    final car = config.car!;
    if (_carDraft.length >= car.maxPoints) {
      _snack('경로점은 최대 ${car.maxPoints}개입니다', Colors.red.shade800);
      return;
    }
    final m = car.mapMarginCm;
    if (cm.dx < m || cm.dy < m || cm.dx > config.mapWidthCm - m || cm.dy > config.mapHeightCm - m) {
      _snack('지도 가장자리(${m.toStringAsFixed(0)}cm 안쪽)에는 경로점을 놓을 수 없습니다', Colors.red.shade800);
      return;
    }
    setState(() => _carDraft = [
          ..._carDraft,
          Offset(double.parse(cm.dx.toStringAsFixed(1)), double.parse(cm.dy.toStringAsFixed(1))),
        ]);
  }

  // ---------------------------------------------------------------- 위치 추적 카메라 (11장)

  Widget _visionPanel(AppConfig config, DroneState? st) {
    final v = st?.vision;
    final current = v?.mode;
    // 바꿀 수 없는 이유 (null이면 바꿀 수 있음)
    final String? blocked;
    if (!_c.online) {
      blocked = '서버에 연결되어 있지 않습니다';
    } else if (st == null) {
      blocked = '드론 상태를 기다리는 중';
    } else if (!st.canSwitchVision) {
      blocked = '${modeKo(st.mode)}에는 바꿀 수 없습니다 — 정지(호버링)나 착지 후 바꾸세요';
    } else if (_switchingMode) {
      blocked = '전환 명령 보내는 중…';
    } else {
      blocked = null;
    }

    final String statusText;
    final Color statusColor;
    if (v == null) {
      statusText = '카메라 상태 모름';
      statusColor = Colors.black54;
    } else if (!v.bridgeConnected) {
      statusText = '위치 인식 프로그램 연결 안 됨';
      statusColor = Colors.red.shade700;
    } else if (v.switching) {
      statusText = '전환 중… (지금 ${visionModeShort(v.bridgeMode)})';
      statusColor = Colors.orange.shade900;
    } else if (v.cameraOk == false) {
      statusText = '카메라 이상';
      statusColor = Colors.red.shade700;
    } else if (v.cameraOk == null) {
      statusText = '카메라 상태 확인 중';
      statusColor = Colors.orange.shade900;
    } else {
      statusText = '카메라 정상${v.videoLive ? ' · 영상 수신 중' : ' · 영상 없음'}';
      statusColor = v.videoLive ? Colors.green.shade800 : Colors.orange.shade900;
    }

    return Container(
      key: const Key('vision-panel'),
      width: double.infinity,
      color: Colors.blueGrey.shade50,
      padding: const EdgeInsets.fromLTRB(12, 4, 12, 4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Text('위치 카메라 ', style: TextStyle(color: Colors.black54)),
              Expanded(
                child: SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  child: Row(
                    children: [
                      for (final m in config.visionModes)
                        Padding(
                          padding: const EdgeInsets.only(right: 6),
                          child: ChoiceChip(
                            key: Key('vision-mode-$m'),
                            label: Text(visionModeKo(m)),
                            selected: m == current,
                            visualDensity: VisualDensity.compact,
                            onSelected: (blocked != null || m == current)
                                ? null
                                : (_) => _setVisionMode(m),
                          ),
                        ),
                    ],
                  ),
                ),
              ),
            ],
          ),
          Text(statusText,
              key: const Key('vision-status'),
              style: TextStyle(color: statusColor, fontWeight: FontWeight.bold)),
          if (blocked != null && _c.online && st != null)
            Text(blocked,
                key: const Key('vision-blocked'),
                style: const TextStyle(color: Colors.black54, fontSize: 12)),
        ],
      ),
    );
  }

  Future<void> _setVisionMode(String mode) async {
    setState(() => _switchingMode = true);
    final r = await _c.setVisionMode(mode);
    if (!mounted) return;
    setState(() => _switchingMode = false);
    final name = '카메라 전환(${visionModeKo(mode)})';
    if (!r.ok && r.error == 'BUSY') {
      _snack('$name 실패: 비행 중이거나 다른 앱이 명령권을 가지고 있어 바꿀 수 없습니다. '
          '정지(호버링)·착지 후 다시 시도하세요', Colors.red.shade800);
    } else {
      _showResult(name, r);
    }
  }

  // ---------------------------------------------------------------- 다른 화면

  void _openVideo() {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => VideoScreen(client: _c, videoConnector: widget.videoConnector),
    ));
  }

  void _openSettings() {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => SettingsScreen(client: _c),
    ));
  }

  void _openIncidents() {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => IncidentListScreen(client: _c),
    ));
  }

  // ---------------------------------------------------------------- 제어 버튼

  Widget _controlButtons(AppConfig config, DroneState? st) {
    // 이륙: 착지 상태에서만 누를 수 있다. 출동과 같은 사전 검사(서버·드론 연결, 배터리)를 하고, 서버도 다시 검사한다.
    final landed = st != null && !st.flying && st.mode == 'idle';
    return Padding(
      padding: const EdgeInsets.all(8),
      child: Row(
        children: [
          Expanded(
            child: _bigButton(
              key: const Key('btn-takeoff'),
              label: '이륙',
              icon: Icons.flight_takeoff,
              color: Colors.green.shade700,
              onPressed: landed ? () => _takeoff(config, st) : null,
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            child: _bigButton(
              key: const Key('btn-stop'),
              label: '정지',
              icon: Icons.pan_tool,
              color: Colors.amber.shade800,
              onPressed: () => _run('정지(호버링)', _c.stop),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            child: _bigButton(
              key: const Key('btn-land'),
              label: '착륙',
              icon: Icons.flight_land,
              color: Colors.blue.shade700,
              onPressed: () => _run('착륙', _c.land),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            child: _bigButton(
              key: const Key('btn-home'),
              label: '귀환',
              icon: Icons.home,
              color: Colors.teal.shade700,
              onPressed: () => _run('귀환', _c.returnHome),
            ),
          ),
        ],
      ),
    );
  }

  Future<void> _takeoff(AppConfig config, DroneState st) async {
    final notReady = checkDispatchReady(
      config: config,
      serverOnline: _c.online,
      droneConnected: st.connected,
      batteryPct: st.batteryPct,
    );
    if (notReady != null) {
      _snack('이륙할 수 없습니다: $notReady', Colors.red.shade700);
      return;
    }
    await _run('이륙', _c.takeoff);
  }

  Future<void> _run(String name, Future<CmdResult> Function() send) async {
    final r = await send();
    if (mounted) _showResult(name, r);
  }

  Future<void> _confirmEmergency() async {
    final yes = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        icon: const Icon(Icons.warning, color: Colors.red, size: 48),
        title: const Text('비상 정지'),
        content: const Text(
          '모터가 즉시 멈추고 드론이 그 자리에서 떨어집니다.\n'
          '사람이 다치거나 드론이 부서질 위험이 있을 때만 사용하세요.\n\n'
          '정말 실행할까요?',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('취소', style: TextStyle(fontSize: 18)),
          ),
          FilledButton(
            key: const Key('btn-emergency-confirm'),
            style: FilledButton.styleFrom(backgroundColor: Colors.red.shade800),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('모터 정지', style: TextStyle(fontSize: 18)),
          ),
        ],
      ),
    );
    if (yes == true) await _run('비상 정지', _c.emergency);
  }

  Widget _bigButton({
    required Key key,
    required String label,
    required IconData icon,
    required Color color,
    required VoidCallback? onPressed,
  }) {
    return SizedBox(
      height: 56,
      child: FilledButton.icon(
        key: key,
        style: FilledButton.styleFrom(
          backgroundColor: color,
          textStyle: const TextStyle(fontSize: 18, fontWeight: FontWeight.bold),
        ),
        onPressed: onPressed,
        icon: Icon(icon),
        label: FittedBox(child: Text(label)),
      ),
    );
  }

  // ---------------------------------------------------------------- 알림

  void _showResult(String name, CmdResult r) {
    _snack(
      r.ok ? '$name 명령을 보냈습니다' : '$name 실패: ${r.koreanMessage}',
      r.ok ? Colors.green.shade800 : Colors.red.shade800,
    );
  }

  void _showEvent(DroneEvent e) {
    final color = switch (e.level) {
      'error' => Colors.red.shade800,
      'warn' => Colors.orange.shade800,
      _ => Colors.blueGrey.shade700,
    };
    _snack(e.message.isEmpty ? e.code : e.message, color);
  }

  /// 지금 보여 주는 알림 (문장, 색)
  (String, Color)? _notice;
  Timer? _noticeTimer;

  void _snack(String text, Color color) {
    _noticeTimer?.cancel();
    setState(() => _notice = (text, color));
    _noticeTimer = Timer(_noticeDuration, () {
      if (mounted) setState(() => _notice = null);
    });
  }

  static const _noticeDuration = Duration(seconds: 4);

  Widget _noticeBox((String, Color) n) {
    final (text, color) = n;
    return Material(
      key: const Key('notice'),
      color: color,
      elevation: 4,
      borderRadius: BorderRadius.circular(8),
      child: InkWell(
        borderRadius: BorderRadius.circular(8),
        onTap: () => setState(() => _notice = null), // 누르면 닫힘
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          child: Text(text,
              style: const TextStyle(color: Colors.white, fontSize: 16)),
        ),
      ),
    );
  }
}
