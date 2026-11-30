// docs/api.md v0.9 앱 기능 시험: 검은 테두리 사진 확인(mode inspecting), LLM 판별 결과(incident_update)
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:drone_control/config.dart';
import 'package:drone_control/drone_client.dart';
import 'package:drone_control/main.dart';
import 'package:drone_control/protocol.dart';

import 'v07_test.dart' show configV07, stateV07;
import 'widget_test.dart' show FakeLink;

/// v0.9 서버 config: 검은 테두리 방식이라 photo_slots가 비어 있다 (3.1)
Map<String, dynamic> configV09() => {...configV07(), 'api_version': '0.9', 'photo_slots': <Object>[]};

/// docs/api.md 14.5 예시의 detection
const detectionJson = {
  'observations': '건물 앞 바닥에 불꽃과 검은 연기가 보인다',
  'image_quality': 'good',
  'is_abnormal': true,
  'category': 'fire',
  'urgency': 'high',
  'needs_human_review': true,
  'description': '건물 앞에서 연기가 난다',
  'model': 'gpt-6-luna',
};

/// 검은 테두리 사진 사건 (3.5 형식, v0.9 필드 포함)
Map<String, dynamic> borderIncident({
  String id = 'inc-5',
  double ts = 1763000500.5,
  String status = 'pending',
  Map<String, dynamic>? detection,
  String? error,
}) =>
    {
      'id': id,
      'ts': ts,
      'slot': null,
      'place': null,
      'pos': {'x_cm': 120.0, 'y_cm': 150.0},
      'geo': {'lat': 36.3662462, 'lon': 127.3603673},
      'drone_pos': {'x_cm': 121.0, 'y_cm': 149.0, 'z_cm': 30.0},
      'photo_url': '/incidents/$id/photo.jpg',
      'mode': 'tt_down',
      'method': 'border',
      'detection': detection,
      'detection_status': status,
      'detection_error': error,
      'capture_id': 'cap-3',
    };

Map<String, dynamic> updateMsg(Map<String, dynamic> inc) => {'type': 'incident_update', 'incident': inc};

void main() {
  group('v0.9 메시지 파싱', () {
    test('incident: method border, detection_status, capture_id', () {
      final i = (ServerMessage.parse(jsonEncode({'type': 'incident', 'incident': borderIncident()}))
              as IncidentMsg)
          .incident;
      expect(i.method, 'border');
      expect(incidentMethodKo(i.method), '검은 테두리 사진');
      expect(i.detectionStatus, 'pending');
      expect(i.detectionPending, isTrue);
      expect(i.detectionFinished, isFalse);
      expect(i.detectionError, isNull);
      expect(i.captureId, 'cap-3');
      expect(i.detection, isNull);
      expect(i.placeText, '장소 모름');
    });

    test('detection_status가 없으면(이전 서버) detection으로 정한다, 모르는 값도 같다', () {
      final base = borderIncident()..remove('detection_status');
      expect(Incident.fromJson(base)!.detectionStatus, 'off');
      expect(Incident.fromJson({...base, 'detection': detectionJson})!.detectionStatus, 'done');
      expect(Incident.fromJson({...base, 'detection_status': 'weird'})!.detectionStatus, 'off');
    });

    test('incident_update: 판별 결과 전체 필드 (14.5)', () {
      final msg = ServerMessage.parse(
          jsonEncode(updateMsg(borderIncident(status: 'done', detection: detectionJson))));
      expect(msg, isA<IncidentUpdateMsg>());
      final i = (msg as IncidentUpdateMsg).incident;
      expect(i.detectionStatus, 'done');
      expect(i.detectionFinished, isTrue);
      final d = i.detection!;
      expect(d.isAbnormal, isTrue);
      expect(d.category, 'fire');
      expect(d.urgency, 'high');
      expect(d.needsHumanReview, isTrue);
      expect(d.imageQuality, 'good');
      expect(d.description, '건물 앞에서 연기가 난다');
      expect(d.observations, '건물 앞 바닥에 불꽃과 검은 연기가 보인다');
      expect(d.model, 'gpt-6-luna');
    });

    test('incident_update: 실패 이유', () {
      final i = (ServerMessage.parse(jsonEncode(updateMsg(borderIncident(
              status: 'failed', error: 'OpenAI API 키가 없습니다 (server/.env)')))) as IncidentUpdateMsg)
          .incident;
      expect(i.detectionStatus, 'failed');
      expect(i.detectionError, 'OpenAI API 키가 없습니다 (server/.env)');
      expect(i.detection, isNull);
      // 사건이 없는 update는 버린다
      expect(ServerMessage.parse(jsonEncode({'type': 'incident_update'})), isNull);
    });

    test('mode inspecting: 한국어 이름, 카메라 전환은 막힘', () {
      expect(modeKo('inspecting'), '사진 확인 중');
      final st = DroneState.fromJson(stateV07(mode: 'inspecting'));
      expect(st.canSwitchVision, isFalse);
    });

    test('한국어 표시: 긴급도·사진 상태·종류·판별 상태', () {
      expect(['none', 'low', 'medium', 'high'].map(urgencyKo), ['없음', '낮음', '보통', '높음']);
      expect(imageQualityKo('degraded'), '흐림·일부 가림');
      expect(categoryKo('fire'), '화재 (fire)');
      expect(categoryKo('strange_thing'), 'strange_thing'); // 모르는 값은 그대로
      expect(detectionStatusKo('pending'), '판별 중');
      expect(detectionStatusKo('off'), '판별 없음');
    });

    test('config: 슬롯 없음이 기본 (v0.9 검은 테두리 방식)', () {
      expect(AppConfig.fallback.photoSlots, isEmpty);
      final c = (ServerMessage.parse(jsonEncode(configV09())) as ConfigMsg).config;
      expect(c.photoSlots, isEmpty);
    });
  });

  group('DroneClient 판별 결과', () {
    late FakeLink link;
    late DroneClient client;
    late List<Incident> news, results;

    setUp(() async {
      link = FakeLink();
      client = DroneClient(connector: (_) async => link)..connect(Uri.parse('ws://t:8000/ws'));
      await Future<void>.delayed(Duration.zero);
      news = [];
      results = [];
      client.newIncidents.listen(news.add);
      client.detectionResults.listen(results.add);
    });
    tearDown(() => client.dispose());

    test('incident_update는 같은 id@ts 사건을 제자리에서 바꾸고, 새 사건 알림 없이 결과 알림 1번', () async {
      link.push({'type': 'incident', 'incident': borderIncident(id: 'inc-5', ts: 5)});
      link.push({'type': 'incident', 'incident': borderIncident(id: 'inc-6', ts: 6)});
      await Future<void>.delayed(Duration.zero);
      expect(news.length, 2);
      client.setAcked(client.incidentByKey('inc-5@5.0')!, true);

      final done = borderIncident(id: 'inc-5', ts: 5, status: 'done', detection: detectionJson);
      link.push(updateMsg(done));
      link.push(updateMsg(done)); // 같은 결과가 다시 와도 알림은 한 번
      await Future<void>.delayed(Duration.zero);

      expect(client.incidents.map((i) => i.key), ['inc-6@6.0', 'inc-5@5.0']); // 순서 그대로
      expect(client.incidentByKey('inc-5@5.0')!.detectionStatus, 'done');
      expect(client.incidentByKey('inc-6@6.0')!.detectionStatus, 'pending');
      expect(news.length, 2); // 새 사건 알림은 늘지 않음
      expect(results.single.key, 'inc-5@5.0');
      expect(client.isAcked(client.incidentByKey('inc-5@5.0')!), isTrue); // 확인 표시 유지
    });

    test('목록에 없는 사건의 update는 맨 앞에 넣는다 (새 사건 알림 없음)', () async {
      link.push({'type': 'incident', 'incident': borderIncident(id: 'inc-1', ts: 1)});
      link.push(updateMsg(borderIncident(id: 'inc-2', ts: 2, status: 'failed', error: '시간 초과')));
      await Future<void>.delayed(Duration.zero);
      expect(client.incidents.map((i) => i.id), ['inc-2', 'inc-1']);
      expect(news.single.id, 'inc-1');
      expect(results.single.detectionError, '시간 초과');
    });

    test('아직 판별 중인 update는 결과 알림을 보내지 않는다', () async {
      link.push({'type': 'incident', 'incident': borderIncident(id: 'inc-1', ts: 1)});
      link.push(updateMsg(borderIncident(id: 'inc-1', ts: 1)));
      await Future<void>.delayed(Duration.zero);
      expect(results, isEmpty);
      expect(client.incidents.single.detectionPending, isTrue);
    });
  });

  group('v0.9 화면', () {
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
      link.push(configV09());
      link.push(state ?? stateV07());
      await tester.pump();
    }

    Future<void> finish(WidgetTester tester) async {
      await tester.pumpWidget(const SizedBox());
      client.dispose();
    }

    /// 화면 이동 애니메이션만 끝낸다 (판별 중 원형 표시는 계속 돌아 pumpAndSettle을 쓸 수 없다)
    Future<void> settle(WidgetTester tester) async {
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
    }

    testWidgets('사진 확인 중: 상태 줄·배너, 정지·착륙·귀환은 그대로 누를 수 있다', (tester) async {
      await start(tester, state: stateV07(mode: 'inspecting'));
      expect(find.byKey(const Key('inspecting-banner')), findsOneWidget);
      expect(find.textContaining('모드 사진 확인 중', findRichText: true), findsOneWidget);
      ButtonStyleButton btn(String k) => tester.widget<ButtonStyleButton>(find.byKey(Key(k)));
      for (final k in ['btn-stop', 'btn-land', 'btn-home', 'btn-dispatch']) {
        expect(btn(k).onPressed, isNotNull, reason: k);
      }
      expect(btn('btn-takeoff').onPressed, isNull);
      // 카메라 전환은 막힌다
      expect(tester.widget<ChoiceChip>(find.byKey(const Key('vision-mode-esp32'))).onSelected, isNull);

      await tester.tap(find.byKey(const Key('btn-stop')));
      await tester.pump();
      expect(link.cmds.last['cmd'], 'stop');
      link.push({'type': 'ack', 'id': link.cmds.last['id'], 'ok': true});
      link.push(stateV07(mode: 'hovering'));
      await tester.pump();
      expect(find.byKey(const Key('inspecting-banner')), findsNothing);
      await finish(tester);
    });

    testWidgets('photo_slots가 비면 슬롯을 그리지 않고, 출동 안내가 검은 테두리 방식으로 바뀐다', (tester) async {
      await start(tester);
      expect(find.byKey(const Key('slot-1')), findsNothing);
      await tester.tap(find.byKey(const Key('btn-dispatch')));
      await tester.pump();
      expect(find.textContaining('검은 테두리 사진이 보이면'), findsOneWidget);
      expect(find.textContaining('S1~S4'), findsNothing);
      await finish(tester);
    });

    testWidgets('상세 화면: 판별 중 → 결과가 오면 열린 채로 바뀌고 결과 알림이 뜬다', (tester) async {
      await start(tester);
      link.push({'type': 'incident', 'incident': borderIncident()});
      await tester.pump();
      expect(find.byKey(const Key('incident-alert')), findsOneWidget);
      expect(find.textContaining('AI 판별 중'), findsOneWidget);

      await tester.tap(find.byKey(const Key('incident-alert')));
      await settle(tester);
      expect(find.byKey(const Key('detection-pending')), findsOneWidget);
      expect(find.textContaining('판별 중…'), findsOneWidget);
      expect(find.text('검은 테두리 사진'), findsOneWidget); // 방식

      link.push(updateMsg(borderIncident(status: 'done', detection: detectionJson)));
      await tester.pump();
      // 상세 화면이 그대로 열린 채 결과로 바뀜
      expect(find.byKey(const Key('detection-pending')), findsNothing);
      expect(find.byKey(const Key('detection')), findsOneWidget);
      expect(find.text('AI 판별: 이상 있음'), findsOneWidget);
      expect(find.byKey(const Key('detection-review')), findsOneWidget);
      expect(find.text('화재 (fire)'), findsOneWidget);
      expect(find.text('높음'), findsOneWidget);
      expect(find.text('좋음'), findsOneWidget);
      expect(find.text('건물 앞 바닥에 불꽃과 검은 연기가 보인다'), findsOneWidget);
      expect(find.text('gpt-6-luna'), findsOneWidget);

      // 결과 알림: 종류·긴급도·설명
      expect(find.byKey(const Key('detection-alert')), findsOneWidget);
      expect(find.text('AI 판별: 이상 있음 · 화재 (fire)'), findsOneWidget);
      expect(find.textContaining('긴급도 높음 · 사람 확인 필요'), findsOneWidget);
      expect(find.text('건물 앞에서 연기가 난다'), findsNWidgets(2)); // 알림 + 상세
      await tester.pump(const Duration(seconds: 16));
      expect(find.byKey(const Key('detection-alert')), findsNothing);
      await finish(tester);
    });

    testWidgets('결과 알림이 새 사건 알림을 대신하고, 누르면 상세 화면', (tester) async {
      await start(tester);
      link.push({'type': 'incident', 'incident': borderIncident()});
      link.push(updateMsg(borderIncident(
          status: 'done',
          detection: {...detectionJson, 'is_abnormal': false, 'category': 'normal', 'urgency': 'none',
            'needs_human_review': false, 'description': '이상 없음'})));
      await tester.pump();
      expect(find.byKey(const Key('incident-alert')), findsNothing);
      expect(find.text('AI 판별: 이상 없음'), findsOneWidget);
      await tester.tap(find.byKey(const Key('detection-alert')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('detection-alert')), findsNothing);
      expect(find.byKey(const Key('detection')), findsOneWidget);
      expect(find.text('없음'), findsOneWidget); // 긴급도
      expect(find.byKey(const Key('detection-review')), findsNothing);
      await finish(tester);
    });

    testWidgets('판별 실패: 알림과 상세에 이유를 보여 준다', (tester) async {
      await start(tester);
      link.push({'type': 'incidents', 'items': [borderIncident()]});
      await tester.pump();
      link.push(updateMsg(borderIncident(status: 'failed', error: 'OpenAI API 키가 없습니다')));
      await tester.pump();
      expect(find.byKey(const Key('detection-alert')), findsOneWidget);
      expect(find.text('판별 실패: 장소 모름'), findsOneWidget);
      expect(find.text('OpenAI API 키가 없습니다'), findsOneWidget);
      await tester.tap(find.byKey(const Key('detection-alert')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('detection-failed')), findsOneWidget);
      expect(find.text('판별 실패: OpenAI API 키가 없습니다'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('판별 없음(off)', (tester) async {
      await start(tester);
      link.push({'type': 'incidents', 'items': [borderIncident(status: 'off')]});
      await tester.pump();
      await tester.tap(find.byKey(const Key('btn-incidents')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('incident-chip-inc-5@1763000500.5')), findsNothing);
      await tester.tap(find.byKey(const Key('incident-inc-5@1763000500.5')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('detection-none')), findsOneWidget);
      expect(find.textContaining('판별 없음'), findsOneWidget);
      await finish(tester);
    });

    testWidgets('사건 목록: 판별 상태 표시 (판별 중 / 이상·긴급도 / 실패)', (tester) async {
      await start(tester);
      link.push({
        'type': 'incidents',
        'items': [
          borderIncident(id: 'inc-3', ts: 3, status: 'done', detection: detectionJson),
          borderIncident(id: 'inc-2', ts: 2, status: 'failed', error: 'x'),
          borderIncident(id: 'inc-1', ts: 1),
        ],
      });
      await tester.pump();
      await tester.tap(find.byKey(const Key('btn-incidents')));
      await settle(tester);
      Finder chip(String key, String text) => find.descendant(
          of: find.byKey(Key('incident-chip-$key')), matching: find.text(text));
      expect(chip('inc-3@3.0', '이상 · 긴급도 높음'), findsOneWidget);
      expect(chip('inc-2@2.0', '판별 실패'), findsOneWidget);
      expect(chip('inc-1@1.0', '판별 중'), findsOneWidget);

      // 목록을 보는 중에 결과가 오면 표시가 바뀐다
      link.push(updateMsg(borderIncident(
          id: 'inc-1', ts: 1, status: 'done', detection: {...detectionJson, 'urgency': 'medium'})));
      await tester.pump();
      expect(chip('inc-1@1.0', '이상 · 긴급도 보통'), findsOneWidget);
      await finish(tester);
    });
  });

  test('IncidentAlertOverlay가 쓰는 스트림은 dispose 후 닫힌다', () async {
    final c = DroneClient(connector: (_) async => FakeLink());
    final done = Completer<void>();
    c.detectionResults.listen(null, onDone: done.complete);
    c.dispose();
    await done.future;
  });
}
