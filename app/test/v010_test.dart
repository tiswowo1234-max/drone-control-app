// docs/api.md v0.10 앱 기능 시험: 사건 경보 모드 3가지(15장) — 설정 화면, 지도 표시, 경보 태그 사건
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:drone_control/config.dart';
import 'package:drone_control/drone_client.dart';
import 'package:drone_control/main.dart';
import 'package:drone_control/protocol.dart';

import 'v07_test.dart' show configV07, stateV07;
import 'widget_test.dart' show FakeLink;

/// v0.10 서버 config: photo_slots는 항상 전체 + 경보 모드 목록·경보 태그 (15.1)
Map<String, dynamic> configV010() => {
      ...configV07(),
      'api_version': '0.10',
      'incident_modes': ['border', 'slot', 'tag'],
      'alert_tags': [
        {'id': 0, 'x_cm': 20.8, 'y_cm': 241.4},
        {'id': 4, 'x_cm': 120.0, 'y_cm': 150.0},
        {'id': 16, 'x_cm': 200.0, 'y_cm': 60.0},
        {'id': 19, 'x_cm': null, 'y_cm': null}, // 태그 지도에 없음 → 그리지 않음
      ],
    };

Map<String, dynamic> stateV010({String mode = 'hovering', String? incidentMode = 'border'}) =>
    {...stateV07(mode: mode), 'incident_mode': incidentMode};

/// mode 3 경보 태그 사건 (3.5 형식 + tag_id)
Map<String, dynamic> tagIncident({String id = 'inc-7', double ts = 1763000700.5, int tagId = 4}) => {
      'id': id,
      'ts': ts,
      'slot': null,
      'place': null,
      'pos': {'x_cm': 120.0, 'y_cm': 150.0},
      'geo': {'lat': 36.3662462, 'lon': 127.3603673},
      'drone_pos': {'x_cm': 118.0, 'y_cm': 147.0, 'z_cm': 50.0},
      'photo_url': '/incidents/$id/photo.jpg',
      'mode': 'tt_down',
      'method': 'tag',
      'detection': null,
      'detection_status': 'off',
      'detection_error': null,
      'capture_id': null,
      'tag_id': tagId,
    };

void main() {
  group('v0.10 메시지 파싱', () {
    test('config: incident_modes, alert_tags (위치 null 허용)', () {
      final c = (ServerMessage.parse(jsonEncode(configV010())) as ConfigMsg).config;
      expect(c.incidentModes, ['border', 'slot', 'tag']);
      expect(c.alertTags.map((t) => t.id), [0, 4, 16, 19]);
      expect(c.alertTags.first.pos, const Offset(20.8, 241.4));
      expect(c.alertTags.last.pos, isNull);
      expect(c.photoSlots, isNotEmpty); // 항상 전체
    });

    test('config: 이전 서버면 모드 목록 기본값, 경보 태그 없음; 잘못된 태그는 버린다', () {
      final old = AppConfig.fromJson(configV07());
      // (v0.11) 기본 목록에 mode 4 `tag_photo`가 더해졌다
      expect(old.incidentModes, ['border', 'slot', 'tag', 'tag_photo']);
      expect(old.alertTags, isEmpty);
      expect(AppConfig.fallback.incidentModes, ['border', 'slot', 'tag', 'tag_photo']);
      final bad = AppConfig.fromJson({
        ...configV010(),
        'incident_modes': <Object>[],
        'alert_tags': [
          {'x_cm': 1, 'y_cm': 2},
          'x',
          {'id': 7},
        ],
      });
      expect(bad.incidentModes, ['border', 'slot', 'tag', 'tag_photo']);
      expect(bad.alertTags.single.id, 7);
    });

    test('state.incident_mode, 없으면 null; 바꿀 수 있는 상태', () {
      expect(DroneState.fromJson(stateV010(incidentMode: 'tag')).incidentMode, 'tag');
      expect(DroneState.fromJson(stateV07()).incidentMode, isNull);
      bool can(String mode, {bool flying = true}) =>
          DroneState.fromJson({...stateV010(mode: mode), 'flying': flying}).canSwitchIncidentMode;
      expect(can('idle', flying: false), isTrue);
      expect(can('hovering'), isTrue);
      expect(can('emergency', flying: false), isTrue);
      for (final m in ['moving', 'returning', 'taking_off', 'landing', 'following', 'inspecting']) {
        expect(can(m), isFalse, reason: m);
      }
    });

    test('effectiveIncidentMode: 서버 값 우선, 이전 서버는 슬롯 유무로', () {
      final c = AppConfig.fromJson(configV010());
      expect(effectiveIncidentMode(c, DroneState.fromJson(stateV010(incidentMode: 'tag'))), 'tag');
      expect(effectiveIncidentMode(c, DroneState.fromJson(stateV07())), 'slot');
      expect(effectiveIncidentMode(AppConfig.fallback, null), 'border');
    });

    test('incident: method tag, tag_id, 장소 = 경보 태그 n번', () {
      final i = (ServerMessage.parse(jsonEncode({'type': 'incident', 'incident': tagIncident()}))
              as IncidentMsg)
          .incident;
      expect(i.method, 'tag');
      expect(i.isTagAlert, isTrue);
      expect(i.tagId, 4);
      expect(i.placeText, '경보 태그 4번');
      expect(incidentMethodKo('tag'), '경보 태그');
      expect(i.detectionStatus, 'off');
      // 서버가 같은 문장을 place로 보내도 두 번 쓰지 않는다
      expect(Incident.fromJson({...tagIncident(), 'place': '경보 태그 4번'})!.placeText, '경보 태그 4번');
      // 다른 방식은 tag_id 없음
      expect(Incident.fromJson({...tagIncident(), 'method': 'border', 'tag_id': null})!.tagId, isNull);
    });

    test('경보 모드 이름: 실제 태그 번호를 넣는다', () {
      expect(incidentModeTitle('border'), 'mode 1 · 검은 테두리 사진 (AI 판별)');
      expect(incidentModeTitle('slot'), 'mode 2 · S1~S4 슬롯');
      expect(incidentModeTitle('tag', [0, 4, 16, 19]), 'mode 3 · 경보 태그 (0·4·16·19번)');
      expect(incidentModeTitle('tag'), 'mode 3 · 경보 태그');
    });
  });

  group('DroneClient 경보 모드 명령', () {
    test('setIncidentMode → cmd set_incident_mode, BUSY ack 전달', () async {
      final link = FakeLink();
      final client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://t:8000/ws'));
      await Future<void>.delayed(Duration.zero);
      final f = client.setIncidentMode('tag');
      final cmd = link.cmds.single;
      expect(cmd['cmd'], 'set_incident_mode');
      expect(cmd['mode'], 'tag');
      link.push({
        'type': 'ack',
        'id': cmd['id'],
        'ok': false,
        'error': 'BUSY',
        'message': '착지 상태나 호버링 중에만 경보 모드를 바꿀 수 있습니다',
      });
      final r = await f;
      expect(r.ok, isFalse);
      expect(r.error, 'BUSY');
      client.dispose();
    });

    test('TAG_ALERT event는 다른 경고처럼 화면에 전달된다', () async {
      final link = FakeLink();
      final client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://t:8000/ws'));
      await Future<void>.delayed(Duration.zero);
      final events = <DroneEvent>[];
      client.events.listen(events.add);
      link.push({'type': 'event', 'level': 'warn', 'code': 'TAG_ALERT', 'message': '경보 태그 4번 인식'});
      await Future<void>.delayed(Duration.zero);
      expect(events.single.code, 'TAG_ALERT');
      client.dispose();
    });
  });

  group('v0.10 화면', () {
    late FakeLink link;
    late DroneClient client;

    Future<void> start(WidgetTester tester, {Map<String, dynamic>? state}) async {
      tester.view.physicalSize = const Size(1080, 2340);
      tester.view.devicePixelRatio = 2.75; // 약 393 x 851
      addTearDown(tester.view.reset);
      link = FakeLink();
      client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://test:8000/ws'));
      await tester.pumpWidget(DroneControlApp(client: client));
      await tester.pump();
      link.push(configV010());
      link.push(state ?? stateV010());
      await tester.pump();
    }

    Future<void> finish(WidgetTester tester) async {
      await tester.pumpWidget(const SizedBox());
      client.dispose();
    }

    Future<void> openSettings(WidgetTester tester) async {
      await tester.tap(find.byKey(const Key('btn-settings')));
      await tester.pumpAndSettle();
    }

    ListTile tile(WidgetTester tester, String m) =>
        tester.widget<ListTile>(find.byKey(Key('incident-mode-$m')));

    testWidgets('설정: 세 모드가 보이고 현재 값이 선택, 누르면 set_incident_mode', (tester) async {
      await start(tester);
      await openSettings(tester);
      expect(find.text('mode 1 · 검은 테두리 사진 (AI 판별)'), findsOneWidget);
      expect(find.text('mode 2 · S1~S4 슬롯'), findsOneWidget);
      expect(find.text('mode 3 · 경보 태그 (0·4·16·19번)'), findsOneWidget);
      expect(tile(tester, 'border').selected, isTrue);
      expect(tile(tester, 'border').onTap, isNull); // 이미 선택된 것
      expect(tile(tester, 'tag').onTap, isNotNull);
      expect(find.byKey(const Key('incident-mode-blocked')), findsNothing);

      await tester.tap(find.byKey(const Key('incident-mode-tag')));
      await tester.pump();
      expect(link.cmds.last['cmd'], 'set_incident_mode');
      expect(link.cmds.last['mode'], 'tag');
      link.push({'type': 'ack', 'id': link.cmds.last['id'], 'ok': true});
      link.push(stateV010(incidentMode: 'tag'));
      await tester.pump();
      await tester.pump();
      expect(tile(tester, 'tag').selected, isTrue);
      expect(tile(tester, 'border').selected, isFalse);
      expect(find.textContaining('명령을 보냈습니다'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('설정: 이동 중에는 막히고 안내가 보인다, BUSY 응답도 보여 준다', (tester) async {
      await start(tester, state: stateV010(mode: 'moving'));
      await openSettings(tester);
      for (final m in ['border', 'slot', 'tag']) {
        expect(tile(tester, m).onTap, isNull, reason: m);
      }
      expect(tile(tester, 'slot').enabled, isFalse);
      expect(find.byKey(const Key('incident-mode-blocked')), findsOneWidget);
      expect(find.textContaining('이동 중에는 바꿀 수 없습니다'), findsOneWidget);

      // 호버링이 되면 켜진다. 그 사이 서버가 BUSY로 답하면 서버 문장을 보여 준다.
      link.push(stateV010(mode: 'hovering'));
      await tester.pump();
      expect(tile(tester, 'slot').onTap, isNotNull);
      await tester.tap(find.byKey(const Key('incident-mode-slot')));
      await tester.pump();
      link.push({
        'type': 'ack',
        'id': link.cmds.last['id'],
        'ok': false,
        'error': 'BUSY',
        'message': '착지 상태나 호버링 중에만 경보 모드를 바꿀 수 있습니다',
      });
      await tester.pump();
      await tester.pump();
      expect(find.textContaining('실패: 착지 상태나 호버링 중에만'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('설정: 이전 서버(incident_mode 없음)면 막고 이유를 보인다', (tester) async {
      await start(tester, state: stateV07());
      await openSettings(tester);
      expect(tile(tester, 'tag').onTap, isNull);
      expect(find.textContaining('지원하지 않습니다'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('설정: 서버 주소 항목은 그대로 대화상자를 연다', (tester) async {
      await start(tester);
      await openSettings(tester);
      expect(find.text('ws://test:8000/ws'), findsOneWidget);
      await tester.tap(find.byKey(const Key('settings-server')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('server-url-field')), findsOneWidget);
      await tester.tap(find.text('취소'));
      await tester.pumpAndSettle();
      await finish(tester);
    });

    testWidgets('지도 mode 1: 슬롯·경보 태그 없음, 상태 줄에 모드, 테두리 안내', (tester) async {
      await start(tester);
      expect(find.byKey(const Key('slot-1')), findsNothing); // photo_slots가 있어도 숨김
      expect(find.byKey(const Key('alert-tag-4')), findsNothing);
      expect(find.textContaining('mode 1 테두리 사진', findRichText: true), findsOneWidget);
      await tester.tap(find.byKey(const Key('btn-dispatch')));
      await tester.pump();
      expect(find.textContaining('검은 테두리 사진이 보이면'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('지도 mode 2: 슬롯이 보이고 누르면 출동 목표, 슬롯 안내', (tester) async {
      await start(tester, state: stateV010(incidentMode: 'slot'));
      expect(find.byKey(const Key('slot-1')), findsOneWidget);
      expect(find.byKey(const Key('alert-tag-4')), findsNothing);
      expect(find.textContaining('mode 2 슬롯', findRichText: true), findsOneWidget);
      await tester.tap(find.byKey(const Key('slot-4')));
      await tester.pump();
      expect(find.byKey(const Key('dispatch-panel')), findsOneWidget);
      expect(find.textContaining('사진 슬롯 S4'), findsOneWidget);
      // 모드가 바뀌면 슬롯이 사라진다
      link.push(stateV010(incidentMode: 'border'));
      await tester.pump();
      expect(find.byKey(const Key('slot-1')), findsNothing);
      await finish(tester);
    });

    testWidgets('지도 mode 3: 위치를 아는 경보 태그만 그리고 슬롯은 숨김, 태그 안내', (tester) async {
      await start(tester, state: stateV010(incidentMode: 'tag'));
      for (final id in [0, 4, 16]) {
        expect(find.byKey(Key('alert-tag-$id')), findsOneWidget, reason: '$id');
      }
      expect(find.byKey(const Key('alert-tag-19')), findsNothing); // 위치 모름
      expect(find.byKey(const Key('slot-1')), findsNothing);
      expect(find.textContaining('mode 3 경보 태그', findRichText: true), findsOneWidget);
      await tester.tap(find.byKey(const Key('btn-dispatch')));
      await tester.pump();
      expect(find.textContaining('경보 태그(빨간 마름모)가 보이면'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('상태 줄의 경보 모드를 누르면 설정 화면', (tester) async {
      await start(tester);
      await tester.tap(find.byKey(const Key('incident-mode-status')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('incident-mode-tag')), findsOneWidget);
      await finish(tester);
    });

    testWidgets('경보 태그 사건: 알림·상세에 경보 태그 n번, AI 판별 칸 대신 안내', (tester) async {
      await start(tester, state: stateV010(incidentMode: 'tag'));
      link.push({'type': 'event', 'level': 'warn', 'code': 'TAG_ALERT', 'message': '경보 태그 4번 인식: 멈추고 제자리에 떠 있습니다'});
      link.push({'type': 'incident', 'incident': tagIncident()});
      await tester.pump();
      expect(find.textContaining('경보 태그 4번 인식'), findsOneWidget); // event 알림
      expect(find.byKey(const Key('incident-alert')), findsOneWidget);
      expect(find.text('새 사건: 경보 태그 4번'), findsOneWidget);

      await tester.tap(find.byKey(const Key('incident-alert')));
      await tester.pumpAndSettle();
      expect(find.text('사건 경보 태그 4번'), findsOneWidget); // 상단 제목
      expect(find.byKey(const Key('tag-alert-info')), findsOneWidget);
      expect(find.byKey(const Key('detection-none')), findsNothing);
      expect(find.byKey(const Key('detection-pending')), findsNothing);
      expect(find.text('경보 태그'), findsOneWidget); // 방식 줄
      await finish(tester);
    });
  });
}
