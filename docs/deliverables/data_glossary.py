"""Korean names for tables, fields and stored codes, used by export_metadata.py.

The model source has no Korean table names, so this file is the single place for them. export_metadata.py stops when a
table, field name or code value has no entry: add it here together with the migration that introduces it.
"""

# (area code, area name): 'Model=Korean name' items. Django's own tables use '<app>.<Model>'.
AREAS = [
    ('공통·계정', 'auth.Group=Django 기본 그룹;auth.Group_permissions=Django 기본 그룹 권한;auth.Permission=Django 기본 권한;auth.User=로그인 계정;'
     'auth.User_groups=로그인 계정 그룹;auth.User_user_permissions=로그인 계정 권한;contenttypes.ContentType=모델 종류;sessions.Session=서버 세션;'
     'Tenant=고객사;TenantMember=담당 고객사;Organization=조직;Person=사용자;UserProfile=사용자 개인정보;Department=부서;Group=작업 그룹;GroupDepartment=그룹 연결 부서;Membership=그룹 구성원'),
    ('권한·보안', 'RoleGrant=기본 역할 부여;ScopedRoleGrant=범위 지정 역할 부여;RoleDefinition=사용자 정의 역할;CustomRoleGrant=사용자 정의 역할 부여;'
     'RoleMenuPolicy=역할별 메뉴 정책;RoleDataPolicy=역할별 데이터 범위 정책;CredentialState=계정 인증 상태;PasswordHistory=비밀번호 이력;LoginSession=로그인 세션;'
     'LoginThrottle=로그인 시도 제한;SecurityPolicy=보안 정책;SecurityEvent=보안 이벤트;PrivacyAccessEvent=개인정보 접속기록;ObjectSignature=작업 실행 권한;'
     'DataRestriction=조건부 데이터 제한;IdentityProvider=외부 인증 제공자(IdP);ExternalIdentity=외부 계정 연결;Delegation=업무 위임;HRLink=인사 연동 사용자 연결;HRSyncRun=인사 연동 실행'),
    ('서비스 운영', 'ServiceNotice=공지;CatalogProposal=카탈로그 게시 승인;SecurityIncident=보안 사고;RecordDuplicate=중복 연결;ReworkCause=재처리 원인;RecordCorrection=관리자 교정;'
     'Ticket=접수 건(장애·서비스 요청 공통);Incident=장애;ServiceRequest=서비스 요청;TicketResource=접수 건 관련 자산·CI;Comment=댓글;RecordComment=장애·서비스 요청 밖의 기록 댓글;StatusHistory=상태 이력;'
     'RequestPriority=서비스 요청 우선순위;RequestSurvey=서비스 요청 만족도;RequestApproval=서비스 요청 승인;ApprovalDecision=승인 처리 기록;CatalogItem=카탈로그 항목;'
     'CatalogVersion=카탈로그 항목 버전;CatalogAudience=카탈로그 공개 대상;WorkAssignment=담당 배정 이력;ProcessLink=프로세스 이관 연결;AssignmentRule=자동 할당 규칙;'
     'PriorityRule=우선순위 매트릭스;TransferRoute=단계별 이관·액션 허용;RecordDecision=이관·전파 여부 결정;ProcessVariant=유형별 프로세스;IncidentBroadcast=장애 전파;'
     'KnowledgeArticle=지식 문서;KnowledgeLink=지식 연결;Feedback=피드백;RecommendationFeedback=추천 채택 기록;DocumentFolder=문서함 폴더;Document=문서;'
     'DocumentVersion=문서 버전;DocumentLink=문서 연결;RecordReturn=반려 기록;RecordHold=보류 기록;ProxyRegistration=대리 등록;MajorIncident=주요 장애;IncidentParent=장애 부모·자식 연결;'
     'KnowledgeAudience=지식 공개 그룹;KnowledgeRating=지식 평가'),
    ('문제·변경·릴리스', 'CabMember=CAB 위원;'
     'Problem=문제;ProblemIncident=문제 관련 장애;ChangeRequest=변경 요청;ChangeApproval=변경 승인;ChangeCI=변경 대상 CI;ChangeCIUpdate=CI 변경 예정 값;'
     'ChangeFreeze=변경 동결 기간;ChangeHistory=문제·변경·릴리스 상태 이력;ChangeWorkOrder=작업지시(변경·릴리스·서비스 요청);WorkOrderPredecessor=작업지시 선후행;WorkTemplate=작업 묶음;PreApprovedChange=단순 변경 허용 목록;Release=릴리스'),
    ('서비스 수준', 'SlaReport=월간 서비스 보고서;'
     'BusinessCalendar=업무 달력;SLAPolicy=SLA 정책;SLAInstance=SLA 시계;SLAClockEvent=SLA 시계 이벤트;SLAAlert=SLA 임박·초과 알림;TimelinessPolicy=적기처리 정책;'
     'TimelinessTarget=적기처리 목표;TimelinessEvent=적기처리 이력;TimelinessReport=적기처리 보고서;SlaContract=SLA 계약 차수;SlaServiceNode=SLA 계약 서비스 분류;'
     'SlaKpiDefinition=KPI 정의(KPI Pool);SlaContractKpi=계약 KPI;SlaKpiResult=KPI 실적;SlaEvaluation=SLA 월 평가;SlaImprovement=SLA 개선 조치'),
    ('자산·구성', 'CIReview=구성 정보 확인 회차;CICheck=구성항목 확인;'
     'Asset=자산;AssetCustody=자산 지급·반납;AssetHistory=자산 변경 이력;AssetContractLink=자산 계약 연결;ConfigurationItem=구성항목(CI);CiTypeAttribute=CI 유형별 속성;'
     'CIRelation=CI 관계;CIBaseline=구성 기준선;DiscoverySource=CI 수집 출처;DiscoveryCollector=CI 자동 수집기;ReconciliationRun=CI 대사 실행;ReconciliationConflict=CI 대사 충돌;'
     'SoftwareProduct=소프트웨어 제품;SoftwareRule=소프트웨어 이름 정규화 규칙;SoftwareInstall=설치 소프트웨어;Entitlement=소프트웨어 사용권;LicenseAssignment=라이선스 할당'),
    ('구매·재고·계약', 'Supplier=공급업체;Contract=계약;ContractRenewal=계약 갱신;PurchaseRequisition=구매 요청;PurchaseDecision=구매 승인 기록;PurchaseOrder=발주;GoodsReceipt=입고;'
     'Stockroom=창고;StockItem=재고 품목;StockBalance=재고 잔량;StockMovement=재고 이동 원장;StockAsset=재고 장비;StockCount=재고 실사;StockCountLine=재고 실사 품목;SupplierReturn=공급업체 반품'),
    ('구성 플랫폼', 'PolicyValue=정책 값;SettingChange=설정 변경 승인;LaunchCheck=운영 시작 전 확인;EnvironmentChoice=운영 환경 선택;AdminAccess=admin 자동 배정;StandardException=표준 예외;ExceptionLog=표준 예외 이력;ExceptionDocument=표준 예외 근거 문서;NumberCounter=건 번호 순번;'
     'MetaObject=객체 카탈로그;MetaAttribute=객체 속성 카탈로그;MetaDomain=도메인;MetaDomainValue=도메인 값;MetaRelationship=객체 관계 카탈로그;MetaStage=업무 단계;'
     'MetaStageAction=단계별 액션;MetaStatusTransition=상태 전이;MetaApp=애플리케이션 정의;MetaCatalogState=카탈로그 동기화 상태;ConfigApplyRun=구성 적용 실행;SystemProperty=시스템 속성;'
     'RecordStatusDetail=세부 상태;ObjectAttribute=확장 속성 정의;ObjectAttributeIndex=확장 속성 검색 색인;ObjectExtension=확장 속성 값;ObjectRelationship=객체 관계 정의;ObjectScreen=객체 화면 연결;'
     'ObjectProcessBinding=객체 워크플로우 연결;ObjectList=목록 구성;ObjectImport=객체 데이터 가져오기;EntityDefinition=엔티티 정의;EntitySchemaVersion=엔티티 스키마 버전;EntityRecord=엔티티 데이터;'
     'EntityRecordLink=엔티티 데이터 연결;CommonCodeGroup=공통코드 그룹;CommonCodeItem=공통코드 값;MenuLayout=메뉴 배치;StartCenter=시작 센터;InstalledPackage=설치된 표준 패키지;'
     'PackageReview=구성 패키지 검토;PackageRelease=구성 이관 요청;NumberSequence=업무번호 순번;NumberIssue=업무번호 발급 이력'),
    ('워크플로우·자동화', 'ProcessDefinition=화면·워크플로우·결재선 정의;ProcessVersion=화면·워크플로우·결재선 게시 버전;ProcessReview=게시 검토;ProcessRetirement=버전 사용 중지;ApprovalRound=업무 결재 회차;ApprovalSeat=업무 결재자;ProcessBinding=업무 워크플로우 연결;'
     'ProcessRun=워크플로우 실행;ProcessTask=워크플로우 업무;ProcessAssignment=워크플로우 업무 담당자;ProcessArrival=워크플로우 합류 도착;ProcessVote=워크플로우 처리·결재 기록;ProcessEvent=워크플로우 이력;'
     'ConditionDefinition=조건식;DecisionTable=결정 테이블;ActionDefinition=액션;CommTemplate=커뮤니케이션 템플릿;Escalation=에스컬레이션;EscalationLog=에스컬레이션 실행 이력;'
     'ScheduledJob=예약 작업;ScheduledJobRun=예약 작업 실행 이력;WorkerHeartbeat=워커 생존 신호'),
    ('연계·알림', 'IntegrationDefinition=연계 API 정의;IntegrationVersion=연계 API 게시 버전;IntegrationCredential=연계 인증정보;IntegrationClient=외부 호출 클라이언트;IntegrationNetworkPolicy=연계 허용 네트워크;'
     'IntegrationJob=연계 실행;IntegrationEvent=연계 이력;IntegrationDataLink=연계 데이터 연결;IntegrationDataRevision=연계 데이터 수신 이력;ExternalSystem=외부 시스템;ExternalSystemEndpoint=외부 시스템 수신 경로;'
     'InboundCall=수신 호출 기록;IntakeChannel=메일·이벤트 접수 채널;IntakeMessage=접수 메시지;ObjectStructure=연계 객체 구조;PublishChannel=발행 채널;PublishMessage=발행 기록;'
     'GroupwareConnector=그룹웨어 연결;GroupwareApproval=그룹웨어 결재 연계;PipelineConnector=배포 파이프라인 연결;PipelineRun=배포 파이프라인 실행;DeliveryImport=소스·배포 현황 수신;'
     'DeliveryRecord=소스 변경·배포 기록;ChatOpsConnector=메신저 양방향 연결;ChatLinkCode=메신저 계정 연결 코드;ChatAccountLink=메신저 계정 연결;ChatEvent=메신저 명령 수신;'
     'VulnFeed=취약점 점검 수신 경로;VulnFinding=취약점 점검 결과;Notification=알림;NotificationChannel=외부 알림 채널;NotificationDelivery=외부 알림 발송;'
     'PluginBinding=플러그인 연결;PluginRun=플러그인 실행;PluginFailure=플러그인 실패'),
    ('기록·보고', 'RetentionHold=보존 지정;DestructionBatch=파기 목록;DestructionItem=파기 대상;DownloadLog=내려받기 기록;'
     'AuditEvent=감사 이벤트;OutboxEvent=전달 대기 이벤트;IdempotencyRecord=중복 요청 방지 기록;ReportDefinition=보고서 정의;ReportRun=보고서 실행'),
]

# 'field=Korean label'; 'Model.field=label' wins over the plain name.
FIELDS = '''
SettingChange.operation=설정 명령;SettingChange.target=대상;subtarget=세부 대상;SettingChange.payload=입력 값;SettingChange.title=변경 제목;SettingChange.rows=바뀐 행의 이전·이후 값;SettingChange.lines=화면에 보이는 비교;SettingChange.impact=영향 건수;SettingChange.starts_at=적용 시작 일시;SettingChange.reverts_to=되돌리는 변경;SettingChange.error=적용 오류;
ApprovalRound.version=결재선 버전;asked_by=상신자;closed_at=끝난 일시;ApprovalSeat.round=결재 회차;ApprovalSeat.step=단계 순서;ApprovalSeat.kind=결재 구분;ApprovalSeat.mode=완료 조건;refuse=반려 처리 방식;ApprovalSeat.source=결재자 지정 방식;asked_at=결재 요청 일시;decided_by=결정한 사람;
Release.tester=시험 담당;tenant=고객사;Tenant.is_default=기본 고객사 여부;Tenant.calendar=업무 달력;CabMember.deputy=대리자;pending=승인을 기다리는 값;proposed_by=요청한 사람;CICheck.review=확인 회차;closed_by=마감한 사람;DestructionBatch.month=대상 월;logs_before=기록 파기 기준 일시;logs_listed=파기할 기록 수;logs_done=파기한 기록 수;logs_running=기록 파기 중;
grace_days=유예 기간(일);first_by=첫 확인자;first_at=첫 확인 일시;second_by=두 번째 확인자;second_at=두 번째 확인 일시;run_after=파기 예정 일시;cancel_reason=취소 사유;DestructionItem.batch=파기 목록;DestructionItem.files=지운 첨부 수;Group.security=보안 사고 담당;
PolicyValue.exception=허용한 표준 예외;StandardException.grade=중요도;StandardException.standards=벗어난 표준 번호;StandardException.standard_text=표준 내용;StandardException.applied_text=실제 적용 내용;StandardException.alternatives=검토한 대안;StandardException.risk=영향과 위험을 줄이는 방법;StandardException.scope=적용 범위;StandardException.environments=적용할 환경;StandardException.starts_on=적용 시작일;StandardException.urgent=긴급;StandardException.change=연결한 긴급 변경;StandardException.references=변경·릴리스 번호;StandardException.policy_key=정책 식별자;StandardException.policy_values=적용할 정책 값;StandardException.before_values=적용 전 정책 값;StandardException.covers=자동 비교 항목;StandardException.extensions=연장 횟수;StandardException.extension=신청 중인 연장;StandardException.created_by=신청자;StandardException.responsible=맡은 사람;StandardException.first_applied_at=먼저 적용한 일시;StandardException.closed_on=종료일;StandardException.result=종료 결과;StandardException.result_note=종료 내용;StandardException.origin=이관해 온 환경의 승인 정보;ExceptionLog.exception=표준 예외;ExceptionLog.action=한 일;ExceptionLog.actor=한 사람;ExceptionLog.before=앞 값;ExceptionLog.after=뒤 값;ExceptionLog.note=의견;ExceptionDocument.exception=표준 예외;ExceptionDocument.kind=문서 종류;ExceptionDocument.name=문서 이름과 번호;ExceptionDocument.place=적은 위치;ExceptionDocument.address=주소;ExceptionDocument.written_by=적은 사람;ExceptionDocument.checked_by=확인한 사람;ExceptionDocument.checked_at=확인 일시;
LaunchCheck.item=확인 항목;LaunchCheck.action=확정·첫 건 구분;LaunchCheck.value=정해진 값;LaunchCheck.actor=처리한 사람;EnvironmentChoice.value=고른 환경;EnvironmentChoice.before=바꾸기 전 환경;EnvironmentChoice.actor=고른 사람;AdminAccess.role_key=역할 코드;AdminAccess.group=작업 그룹;AdminAccess.customer=고객사;AdminAccess.kept=유지 여부;NumberCounter.prefix=번호 약자;NumberCounter.year=연도;NumberCounter.last=마지막 번호;Organization.common=공통 정책 값을 주는 조직;reverts_to=되돌린 버전;RecordCorrection.after=교정 값;RecordDuplicate.original=원래 건;told_at=결과 안내 일시;released_at=해제 일시;released_by=해제한 사람;release_reason=해제 사유;
ReworkCause.times=재처리 횟수;marked_by=지정한 사람;SlaReport.points=주의할 점;SlaReport.causes=목표 초과 이유와 조치;mail_off=알림 메일 끔;ChangeCIUpdate.chosen=반영 대상 선택;cab_skip_reason=CAB 심의 제외 사유;emergency_kind=긴급 기준;emergency_ref=긴급 근거;
decide_by=되돌리기 결정 시각;backout_choice=되돌리기 결정;backout_reason=결정 사유;backout_chosen_at=결정 일시;backout_confirmed_by=계속 확인자;deploy_outcome=배포 결과;follow_up=실패 처리 결정;follow_reason=실패 처리 사유;Problem.review_on=재검토일;stage_at=접수 단계 시작 일시;
item_minutes=항목 목표 시간(분);lost_at=분실 일시;lost_note=분실 경위;return_due=반납 예정일;accept_asked=인수 확인 요청;accepted_at=인수 확인 일시;accepted_by=인수 확인자;ConfigurationItem.critical=핵심 서비스;ConfigurationItem.retired_at=폐기 일시;
IncidentParent.child=자식 장애;helpful=도움 여부;MajorIncident.lead=책임자;declared_by=지정한 사람;MajorIncident.review=사후 검토;ended_at=끝난 일시;valid_from=유효 시작일;valid_until=유효 종료일;registered_by=대신 등록한 사람;
reason_code=사유 코드;resume_on=재개 예정일;stops_clock=목표 시간 멈춤;replaced=고치기 전 값;SlaEvaluation.month=평가 월;correction_reason=정정 사유;approved_by=승인한 사람;approved_at=승인 일시;finalized_by=확정한 사람;finalized_at=확정 일시;
SlaEvaluation.lines=지표별 점수;SlaEvaluation.summary=총평;customer_opinion=고객 의견;evaluation=월 평가;SlaImprovement.plan=개선 조치;due_on=기한;done_at=완료 일시;WorkTemplate.items=작업지시 목록;asset_action=자산 처리;IncidentBroadcast.point=전파 시점;
edited_by=마지막 수정자;revises=개정 대상 지식;confirmed_at=유효 확인 일시;expiry_notified_at=유효 기간 알림 일시;views=조회 수;ChangeApproval.part=결재 구분;ChangeApproval.decided_by=대신 결정한 사람;Delegation.process=대결 대상 프로세스;pre_approved=허용 목록 항목;emergency_reason=긴급 사유;start_report=착수 보고;
freeze_override=동결 예외 승인;cab_review=CAB 심의 여부;first_completed_at=첫 처리완료 일시;post_due_at=사후 결재 기한;known_error=알려진 오류 여부;resolution_kind=해결 구분;test_result=시험 결과;test_notes=시험 내용·결함;bands=점수 구간표;evidence=증빙;owner_group=담당 그룹;
id=식별자;created_at=생성 일시;organization=조직;row_version=행 버전(동시 수정 확인);active=사용 여부;name=이름;updated_at=수정 일시;updated_by=수정자;code=코드;reason=사유;status=상태;actor=처리자;
object_key=업무 객체;kind=구분;description=설명;person=사용자;ticket=접수 건;version=버전;created_by=생성자;group=그룹;source=출처;object_id=업무 데이터 식별자;number=번호;title=제목;key=키;label=표시 이름;
action=동작;system=시스템 기본 제공 여부;asset=자산;request_id=요청 추적 번호;priority=우선순위;ci=구성항목;type=유형;target=대상;quantity=수량;definition=정의 내용;value=값;contract=계약;item=항목;note=비고;
last_error=마지막 오류;digest=내용 해시;object=객체;decision=결정;order=순서;assignee=담당자;approver=승인자;change=변경;impact=영향도;counts=처리 건수;subject=제목;role=역할;roles=허용 역할;condition=조건식;
published_by=게시자;stockroom=창고;attempts=시도 횟수;next_attempt_at=다음 시도 일시;position=표시 순서;run=실행 건;department=부서;attribute=속성;outcome=결과;error_code=오류 코드;encrypted_secret=암호화된 비밀값;
snapshot=저장 시점 내용;body=본문;finished_at=종료 일시;starts_on=시작일;ends_on=종료일;provider=제공자;run_as=실행 권한 사용자;token_hash=토큰 해시;issued=토큰 발급 여부;urgency=긴급도;resolution=해결 내용;job=작업;
user=로그인 계정;model=모델;starts_at=시작 일시;ends_at=종료 일시;fields=필드 구성;applied_at=적용 일시;requested_by=요청자;planned_start=계획 시작 일시;planned_end=계획 종료 일시;connector=연결 설정;required=필수 여부;
recipients=수신자;error=오류 내용;currency=통화;rows=행 데이터;external_id=외부 식별자;rate_limit=호출 한도;calls=호출 수;window_started=한도 계산 시작 일시;product=제품;reference=참조;entity=엔티티;values=값 목록;
next_run_at=다음 실행 일시;url=주소;dry_run=시험 실행 여부;errors=오류 목록;channel=채널;record=데이터;details=상세 내용;source_key=출처 키;started_at=시작 일시;last_seen_at=마지막 확인 일시;count=건수;
label_override=변경한 표시 이름;binding=연결 설정;target_key=대상 키;configuration=설정 내용;owner=소유자;role_key=역할 키;level=수준;permission=권한;content_type=모델 종류;email=이메일;params=매개변수;approval=승인 건;
location=위치;portal_visible=포털 공개 여부;manufacturer=제조사;serial_number=일련번호;returned_by=반납 처리자;request=요청 건;before_data=변경 전 값;after_data=변경 후 값;keywords=키워드;entity_id=대상 식별자;
catalog_version=카탈로그 항목 버전;round=차수;decided_at=결정 일시;baseline=기준 내용;from_status=이전 상태;to_status=이후 상태;problem=문제;actual_start=실제 시작 일시;actual_end=실제 종료 일시;
external_user=외부 사용자;revoked_at=회수 일시;event_id=이벤트 식별자;supplier=공급업체;previous=이전 건;branch=브랜치;revision=수정 차수;service=서비스;external_url=외부 링크;occurred_at=발생 일시;received_at=수신 일시;
parent=상위 항목;adapter=어댑터;document=문서;endpoint_id=수신 경로 식별자;include_children=하위 포함 여부;synced_at=동기화 일시;operation=작업;protocol=프로토콜;person_ids=사용자 목록;min_severity=최소 심각도;
severity=심각도;link=링크;draft=초안 내용;validation_errors=검증 오류;published=게시 버전;lease_until=점유 만료 일시;completed_at=완료 일시;category=분류;source_id=출처 식별자;source_number=출처 번호;session_key=세션 키;
area=영역;domain=도메인;options=선택 항목;internal_value=내부 값;source_name=출처 이름;statuses=허용 상태;inputs=입력값;recipient=수신자;dedupe_key=중복 방지 키;period=기간;columns=열 구성;applied_by=적용자;reviewer=검토자;
plugin_id=플러그인;plugin_version=플러그인 버전;manifest_digest=매니페스트 해시;binding_version=연결 설정 버전;task=업무;menu_key=메뉴 키;node_key=노드 키;target_id=대상 식별자;on_behalf_of=위임한 사용자;graph=흐름 정의;
due_at=기한;actions=동작 목록;requisition=구매 요청;score=점수;resolved_at=해결 일시;trigger=실행 계기;closed_at=종료 일시;worker=워커;instance=SLA 시계;policy=정책;metric=측정 기준;calendar=업무 달력;receipt=입고;
movement=재고 이동;asset_ids=자산 목록;host=호스트;codename=권한 코드;password=비밀번호 해시;last_login=마지막 로그인;is_superuser=최고 관리자 여부;username=로그인 ID;first_name=이름;last_name=성;is_staff=관리 화면 접근 여부;
is_active=사용 여부;date_joined=가입 일시;invocable=화면 버튼 표시 여부;dialog=대화상자 구성;asset_no=자산 번호;custodian=사용자(보관자);issued_by=지급자;issue_request=지급 관련 요청;issue_location=지급 위치;
issue_reason=지급 사유;returned_at=반납 일시;return_location=반납 위치;return_reason=반납 사유;custody=지급 건;max_priority=적용 우선순위 상한;catalog_item=카탈로그 항목;notify=알림 여부;entity_type=대상 종류;
timezone=시간대;weekdays=근무 요일;holidays=휴일;workflow_version=워크플로우 버전;fulfillment_group=처리 그룹;approval_required=승인 필요 여부;public_to_org=전체 공개 여부;available=신청 가능 여부;proposed=변경 예정 값;
likelihood=발생 가능성;risk=위험도;release=릴리스;implementation_plan=작업 계획;backout_plan=원복 계획;test_plan=시험 계획;backout_performed=원복 수행 여부;outcome_notes=결과 내용;review_notes=검토 내용;
conflict_override=일정 충돌 예외 사유;instructions=작업 지시 내용;result=결과;revoked_reason=회수 사유;command=명령;reply=응답;code_hash=코드 해시;expires_at=만료 일시;used_at=사용 일시;origin=등록 출처;ci_type=CI 유형;
data_type=데이터 유형;author=작성자;visibility=공개 범위;locked=잠금 여부;sort_order=정렬 순서;expression=조건식 내용;statements=실행한 DDL;ci_no=CI 번호;attributes=속성 값;attribute_sources=속성별 출처;merged_into=병합된 CI;
amount=금액;notes=비고;password_changed_at=비밀번호 변경 일시;password_policy_version=비밀번호 정책 버전;force_change=비밀번호 변경 요구;reactivated_at=재활성화 일시;failed_count=연속 실패 횟수;first_failed_at=첫 실패 일시;
locked_until=잠금 해제 일시;mfa_secret=MFA 비밀값(암호화);mfa_last_counter=MFA 마지막 사용 순번;recovery_hashes=복구 코드 해시;purpose=용도;state=상태 내용;delegate=대리 처리자;imported_by=수신 처리자;record_count=수신 건수;
repository=저장소;environment=환경;build_status=빌드 상태;external_actor=외부 계정;last_run=마지막 실행;folder=폴더;current=현재 버전;portal=포털 공개 여부;filename=파일 이름;size=크기;sha256=파일 해시;content=내용;
uploaded_by=올린 사람;upload_key=업로드 키;draft_fields=초안 필드;draft_junction=초안 중간 엔티티 설정;schema_version=스키마 버전;junction_left=연결 왼쪽 대상;junction_right=연결 오른쪽 대상;source_entity=출발 엔티티;
field_key=필드 키;scalar=단일 값;exclusive=단독 사용 여부;junction=중간 엔티티 설정;schema_digest=스키마 해시;interval_minutes=점검 주기(분);last_run_at=마지막 실행 일시;scan_cursor=점검 진행 위치;escalation=에스컬레이션;
point_key=실행 지점 키;sequence=순번;fired_at=실행 일시;last_login_at=마지막 로그인 일시;allowed_networks=허용 네트워크;page=화면;response=답변;handled_by=처리자;received_by=입고 처리자;serials=일련번호 목록;triage=접수 담당 그룹 여부;
deleted_at=삭제 시각;successor=업무를 넘겨받은 그룹;
employee_key=사번 해시;deactivated_by_hr=인사 연동으로 중지됨;warnings=경고;request_hash=요청 해시;response_code=응답 코드;response_body=응답 내용;slug=접속 식별 이름;issuer=발급자 주소;client_id=클라이언트 ID;scopes=허용 범위;
username_claim=로그인 ID 항목;email_claim=이메일 항목;name_claim=이름 항목;allowed_domains=허용 메일 도메인;link_by_email=이메일로 기존 계정 연결;auto_provision=계정 자동 생성;trust_idp_mfa=IdP MFA 인정;source_ip=호출 IP;
pending_reason=대기 사유;message=메시지;group_ids=그룹 목록;sent_by=발송자;installed_by=설치자;installed_at=설치 일시;accept_unknown=미등록 발신자 허용;alert_key=경보 키;sender=발신자;auth_mode=인증 방식;
secret_cipher=암호화된 비밀값;auth_type=인증 유형;external_hash=외부 키 해시;row_digest=행 해시;mapping_version=매핑 버전;initiated_by=실행자;process_task=워크플로우 업무;external_key=외부 키;input_cipher=암호화된 입력;
response_cipher=암호화된 응답;mapped_cipher=암호화된 변환 결과;http_status=HTTP 상태 코드;allowed_hosts=허용 호스트;allowed_private_cidrs=허용 사설망 대역;settings=설정;credential=인증정보;symptom=증상;cause=원인;
audience=공개 대상;published_at=게시 일시;article=지식 문서;entitlement=사용권;assigned_by=할당자;revoked_by=회수자;revoked=회수 여부;since=시작 일시;manager=책임자 여부;groups=그룹 구성;list_columns=목록 열;sections=섹션 구성;
dialogs=대화상자 구성;menu=메뉴 표시;persistence=저장 방식;column=DB 열;searchable=검색 가능 여부;applied=DB 반영 여부;code_group=공통코드 그룹;is_default=기본값 여부;package=업무 패키지;storage=저장소 구분;natural_key=업무 키;
status_attribute=상태 속성;table=DB 테이블;many=여러 건 연결 여부;final=마지막 단계 여부;defaults=기본 설정;from_values=이전 상태 목록;to_value=이후 상태;alert=SLA 알림;event=이벤트;read_at=읽은 일시;template=템플릿;
dispatch_key=발송 키;event_kinds=발송 대상 알림;encrypted_config=암호화된 설정;notification=알림;sent_at=발송 일시;namespace=번호 구분;last_value=마지막 순번;text_value=문자 값;number_value=숫자 값;date_value=날짜 값;
sort_key=정렬 속성;sort_desc=내림차순 여부;page_size=페이지당 건수;auto_start=등록 시 자동 시작;option=권한 항목;access_version=권한 버전;event_type=이벤트 종류;payload=전달 내용;processed_at=처리 일시;manifest=패키지 내용;
excluded=제외 항목;before=적용 전 내용;target_digest=대상 환경 해시;checks=점검 결과;submitted_by=상신자;submitted_at=상신 일시;submit_reason=상신 사유;decided_by=결정자;decision_reason=결정 사유;consumed_at=사용 완료 일시;
password_hash=비밀번호 해시;session_epoch=세션 기준 번호;expires_on=만료일;ref=브랜치·참조;encrypted_credentials=암호화된 인증정보;work_order=작업 지시;enabled=사용 여부;key_digest=키 해시;input_length=입력 길이;
output_length=출력 길이;process=프로세스;client_ip=접속 IP;root_cause=근본 원인;workaround=임시 조치;fork_id=분기 식별자;draft_author=초안 작성자;target_number=대상 번호;block_reason=중단 사유;parent_task=상위 업무;
root_run=최상위 실행;started_by=시작한 사람;data=데이터;child_ids=하위 실행 목록;selector=담당자 지정 방식;frames=분기 위치;mode=처리 방식;timed_out_at=기한 초과 일시;required_ids=필수 처리자 목록;represents=대신한 사용자;
full_plan=상세 계획 필요 여부;work_orders=작업 지시 필요 여부;expedite=긴급 처리 여부;review_required=검토 필요 여부;ci_required=CI 필수 여부;workflow=워크플로우;reviewed_by=검토자;structure=객체 구조;integration=연계 API;
unit_price=단가;total=합계;received_quantity=입고 수량;max_unit_price=단가 상한;requester=요청자;source_request=원 요청;target_label=대상 이름;reasons=추천 근거;current_value=현재 값;incoming_value=수집 값;candidates=후보 목록;
resolved_by=처리자;dataset=데이터셋;schedule=실행 주기;hour=실행 시각;weekday=실행 요일;row_count=행 수;rating=만족도 점수;comment=의견;automatic=자동 종료 여부;read_scope=조회 범위;write_scope=변경 범위;permissions=권한 목록;
menu_keys=메뉴 목록;console_button=콘솔 버튼 표시;interval_seconds=실행 주기(초);run_requested=즉시 실행 요청;lease_owner=점유 워커;last_started_at=마지막 시작 일시;last_finished_at=마지막 종료 일시;
last_success_at=마지막 성공 일시;last_status=마지막 상태;last_count=마지막 처리 건수;resubmission_of=재상신 원 요청;goal=목표 구분;detail=상세;degree=차수;customer=고객;activated_at=활성화 일시;kpi=KPI;minimum=최소 수준;
weight=가중치;accounted_at=시간 계산 기준 일시;response_elapsed_us=응답 경과 시간(마이크로초);resolution_elapsed_us=해결 경과 시간(마이크로초);response_due_at=응답 기한;resolution_due_at=해결 기한;
response_completed_at=응답 완료 일시;paused_at=일시 정지 일시;next_evaluation_at=다음 평가 일시;formula=산식;measure=측정 방식;unit=단위;direction=목표 방향;contract_kpi=계약 KPI;period_start=기간 시작일;period_end=기간 종료일;
numerator=분자;denominator=분모;recorded_by=입력자;response_minutes=응답 목표(분);resolution_minutes=해결 목표(분);warning_percent=임박 알림 기준(%);pause_on_pending=대기 중 시계 정지;raw_name=수집된 이름;raw_version=수집된 버전;
publisher=제작사;pattern=이름 패턴;version_prefix=버전 앞자리;portlets=포틀릿 구성;opened_by=시작한 사람;posted_by=반영한 사람;posted_at=반영 일시;book_quantity=장부 수량;balance_version=잔량 버전;counted_quantity=실사 수량;
counted_by=실사자;tracking=관리 방식;destination=출고·지급 위치;contact=연락처;ticket_type=접수 유형;basis=기한 기준;target_minutes=목표 시간(분);generated_by=작성자;cohort=집계 기준;as_of=기준 일시;totals=집계 결과;
agreed_start_at=합의 시작 일시;requested_due_at=요청 완료 기한;agreed_due_at=합의 완료 기한;completion_source=완료 일시 출처;status_observed=확인한 상태;from_statuses=이전 상태 목록;full_name=성명;given_name=이름;
family_name=성;phone=전화번호;mobile_phone=휴대전화;office_phone=사무실 전화;employee_id=사번;format=수신 형식;due_days=심각도별 조치 기한(일);feed=수신 경로;vuln_id=취약점 식별자;cve=CVE 번호;record_id=조치 앱 데이터;first_seen=처음 발견 일시;last_seen=마지막 발견 일시;
occurrences=발견 횟수;reopened=재발견 횟수;from_group=이전 그룹;to_group=이후 그룹;from_person=이전 담당자;to_person=이후 담당자;pid=프로세스 번호;app_label=앱 이름;session_data=세션 내용;expire_date=만료 일시;
ExternalSystemEndpoint.system=외부 시스템;InboundCall.system=외부 시스템;ProcessVariant.system=기본 제공 여부;IntegrationClient.version=연계 API 게시 버전;IntegrationJob.version=연계 API 게시 버전;
ObjectProcessBinding.version=워크플로우 게시 버전;ObjectScreen.version=화면 게시 버전;ProcessBinding.version=워크플로우 게시 버전;ProcessRun.version=워크플로우 게시 버전;ProcessRetirement.version=사용 중지한 게시 버전;
CIRelation.source=의존하는 CI;CIRelation.target=의존 대상 CI;StockMovement.source=출발 창고;StockMovement.target=도착 창고;SlaContractKpi.target=목표값;TimelinessEvent.target=적기처리 목표;MetaStageAction.target=이관 대상;
CatalogVersion.item=카탈로그 항목;PurchaseRequisition.item=재고 품목;StockAsset.item=재고 품목;StockBalance.item=재고 품목;StockCountLine.item=재고 품목;StockMovement.item=재고 품목;
RecordDecision.value=결정 값(예·아니요);SlaKpiResult.value=실적 값;StockCountLine.count=재고 실사;NumberIssue.run=플러그인 실행;IntegrationDataRevision.job=연계 실행;ScheduledJobRun.job=예약 작업;PublishMessage.job=연계 실행;
AssetHistory.request=관련 요청;StockMovement.request=관련 요청;ProcessVariant.approval=승인 단계 사용 여부;ReconciliationConflict.record=수집 데이터;DecisionTable.state=실행 상태;SlaServiceNode.level=분류 단계;
SlaKpiResult.level=달성 수준;SLAAlert.level=알림 수준;GoodsReceipt.order=발주;SupplierReturn.order=발주;PrivacyAccessEvent.subject=조회 대상자;ExternalIdentity.subject=외부 계정 식별자;IntegrationDataLink.definition=연계 API;
IntegrationVersion.definition=연계 API;ProcessReview.definition=화면·워크플로우 정의;ProcessVersion.definition=화면·워크플로우 정의;ReportRun.definition=보고서;MetaObject.source=모델·엔티티 출처;
SlaContract.provider=서비스 제공자;DeliveryRecord.revision=커밋 식별자;ProcessReview.revision=검토한 초안 차수;MetaAttribute.required=필수 여부;IntegrationDataRevision.link=연계 데이터 연결;ProcessTask.selector=담당자 지정 조건;
ProcessTask.mode=처리 방식(전원·한 명);ObjectSignature.option=실행 항목;MetaStatusTransition.inputs=입력 항목;Notification.link=이동 주소;CIRelation.origin=등록 출처;VulnFinding.reopened=재발견 횟수;
AssignmentRule.group=배정 그룹;Ticket.group=담당 그룹;Problem.group=담당 그룹;ChangeRequest.group=담당 그룹;ChangeWorkOrder.group=담당 그룹;SlaContractKpi.group=측정 대상 그룹;CommonCodeItem.group=공통코드 그룹;
StartCenter.priority=표시 우선순위;SoftwareRule.priority=적용 순서;DiscoverySource.priority=신뢰 순위;SLAPolicy.priority=적용 우선순위;IdempotencyRecord.key=중복 요청 방지 키;ExternalIdentity.provider=외부 인증 제공자;
SecurityPolicy.configuration=정책 값;
BusinessCalendar.holiday_names=휴일 이름;
MetaApp.layout=화면 배치;
'''

# 'value=label'; 'Model.field:value=label' wins over the plain value.
CODES = '''
PHONE=전화;MAIL=메일;POLICY=정책;ChangeRequest.emergency_kind:=정하지 않음;ChangeRequest.emergency_kind:SECURITY=보안 취약점;LEGAL=법규 기한;ChangeRequest.backout_choice:=결정 전;CONTINUE=계속 진행;BACKOUT=되돌리기;SAME=일치;DIFFERENT=차이 있음;MISSING=실물 없음;
ChangeCIUpdate.status:FAILED=반영 실패;SlaContract.status:CANCELLED=작성 취소;ChangeWorkOrder.outcome:=결과 없음;ChangeWorkOrder.follow_up:=결정 전;REWORK=재작업;ChangeWorkOrder.follow_up:BACKOUT=복구;ChangeWorkOrder.follow_up:CONTINUE=계속;OUTAGE=서비스 중단;MAINTENANCE=점검;ServiceNotice.kind:INFO=안내;RecommendationFeedback.kind:CATEGORY=분류;PolicyValue.status:DRAFT=초안;PolicyValue.status:REVIEW=승인 대기;
StandardException.status:DRAFT=작성 중;StandardException.status:REVIEW=승인 대기;StandardException.status:APPROVED=적용 준비;StandardException.status:APPLIED=진행 중;StandardException.status:EXTENDING=연장 승인 대기;StandardException.status:EXPIRED=기한 초과;StandardException.status:CLOSED=종료;StandardException.kind:DEV=개발;StandardException.kind:SET=설정;StandardException.grade:NORMAL=일반;StandardException.grade:MAJOR=중요;StandardException.result:=종료하지 않음;StandardException.result:RETURNED=표준 복귀;StandardException.result:REVISED=표준 개정;StandardException.result:CANCELLED=신청 취소;STD_EXCEPTION=표준 예외;
LaunchCheck.action:CONFIRMED=확정;LaunchCheck.action:STARTED=첫 건 등록으로 정해짐;SettingChange.status:APPROVED=적용 예약;SettingChange.status:DRAFT=확인 전;SettingChange.status:REVIEW=승인 대기;SettingChange.status:APPLIED=적용;SettingChange.status:PAST=되돌림;SettingChange.status:FAILED=적용 실패;PolicyValue.status:APPROVED=적용 예약;PAST=지난 값;PolicyValue.status:FAILED=적용 실패;CLOSE_KIND=종료 구분;RecordCorrection.status:REVIEW=승인 대기;CatalogProposal.status:REVIEW=승인 대기;LISTED=확인 대기;CONFIRMED=유예 중;KEPT=보존;
ESCALATE=초과 뒤 추가 알림;RECORD_NOTICE=업무 진행 알림;SLA_CONTRACT=SLA 계약;SLA_EVALUATION=SLA 월 평가;ASSET=자산;MAJORITY=과반;Problem.resolution_kind:=정하지 않음;PERMANENT=영구 해결;RISK_ACCEPTED=위험 수용;Problem.resolution_kind:UNKNOWN=원인 미확인;
REGULAR=정기;APPROVER=지정 승인자;MANAGER=변경 관리자;CAB=CAB 위원;ChangeApproval.part:BOTH=변경 관리자와 CAB;OPERATION=사후 결재 운영 검토;FINAL=사후 결재 최종 승인;HOWTO=사용 방법;RECEIVE=접수;RecordReturn.kind:RECEIVE=접수 반려;RecordReturn.kind:APPROVAL=승인 반려;PROGRESS=진행 안내;RECOVERY=복구 안내;
APPLYING=적용 대기;COLLECT=실적 수집;RESULT_APPROVAL=실적 승인;EVALUATE=평가 작성;FINALIZE=평가 확정;REPORT=보고·개선;KnowledgeArticle.status:REVIEW=검토;
SERVICE_MANAGER=서비스 관리자;AGENT=담당자;ORG_ADMIN=조직 관리자;RESOURCE_READER=자원 조회자;ASSET_MANAGER=자산 관리자;PROCUREMENT_MANAGER=구매 관리자;STOCK_MANAGER=재고 관리자;DEVELOPER=개발자;
SOLUTION_OPERATOR=솔루션 운영자;CHANGE_MANAGER=변경 관리자;CONFIGURATION_MANAGER=구성 관리자;LICENSE_MANAGER=라이선스 관리자;
UNVERIFIED=입고 확인 전;STOCK=재고;IN_USE=사용 중;RETIRED=폐기;ACTIVE=사용;INACTIVE=미사용;MERGED=병합됨;NEW=등록;ASSIGNED=배정;IN_PROGRESS=처리 중;PENDING=대기;RESOLVED=해결;CLOSED=종료;TRANSFERRED=이관;
PENDING_APPROVAL=승인 대기;APPROVED=승인;FULFILLED=처리 완료;REJECTED=반려;CANCELLED=취소;INCIDENT=장애;SERVICE_REQUEST=서비스 요청;PUBLIC=공개;INTERNAL=내부;RESPONSE=응답;RESOLUTION=해결;WARNING=임박;BREACH=초과;
APPROVAL_REQUESTED=승인 요청;APPROVAL_DECIDED=승인 결과;REQUEST_READY=요청 처리 준비;REQUEST_FULFILLED=요청 처리 완료;REQUEST_CANCELLED=요청 취소;CONTRACT_EXPIRY=계약 만료;REPORT_READY=보고서 완료;SLM_ALERT=서비스 수준 경고;
INCIDENT_BROADCAST=장애 전파;WORK_ASSIGNED=업무 배정;APPROVE=승인;REJECT=반려;REGISTER=등록;UPDATE=정정;VERIFY=입고 확인;ISSUE=지급;RETURN=반납;MOVE=이동;RETIRE=폐기;BULK=수량 관리;SERIALIZED=일련번호 관리;ORDERED=발주;
DRAFT=작성 중;PART_RECEIVED=부분 입고;RECEIVED=입고 완료;RECEIPT=입고;ADJUST_IN=조정 증가;ADJUST_OUT=조정 감소;VENDOR_RET=공급업체 반품;OPEN=열림;COMMITTED=커밋;QUEUED=실행 대기;AWAITING_APPROVAL=승인 대기;RUNNING=실행 중;
SUCCESS=성공;FAILED=실패;NONE=없음;github=GitHub;jenkins=Jenkins;SOURCE=소스 변경;DEPLOYMENT=배포;WORKFLOW=워크플로우;APPROVAL=결재;SCREEN=화면;BLOCKED=중단;COMPLETED=완료;TASK=업무;WAIT=시간 대기;SUBPROCESS=하위 워크플로우;
TRANSFER=이관;API=API 호출;ALL=전원;ANY=한 명;COMPLETE=완료;LEGACY=기존 기능 권한 범위;SELF=본인;DEPARTMENT=소속 부서;SUBTREE=소속·하위 부서;AGREED_START=합의 시작;REQUESTED_DUE=요청 기한;AGREED_DUE=합의 기한;
COMPLETION=완료 건 기준;DUE=기한 도래 건 기준;BEARER=Bearer 토큰;BASIC=Basic 인증;API_KEY=API 키;OAUTH2_CLIENT=OAuth2 클라이언트 인증;REST=REST;SOAP=SOAP;GRAPHQL=GraphQL;WEBHOOK=웹훅;MAPPING_FAILED=응답 변환 실패;
UNKNOWN=결과 불명;EMAIL=이메일;SLACK=Slack;TEAMS=Teams;KAKAOWORK=카카오워크;SMS=문자;SENT=발송;SKIPPED=건너뜀;OIDC=OpenID Connect;SET_ATTRIBUTE=속성 값 변경;NOTIFY=알림;START_WORKFLOW=워크플로우 시작;CHANGE_STATUS=상태 변경;
GROUP=그룹;HIDDEN=숨김;READONLY=읽기 전용;ROW=객체 숨김;BUILTIN=기본 제공 관계;ATTRIBUTE=속성;CSV=CSV 파일;ANALYSIS=원인 분석;KNOWN_ERROR=알려진 오류;PLANNING=계획;BUILD=구축;ASSESSMENT=검토;SCHEDULED=일정 확정;
IMPLEMENTING=작업 중;REVIEW=사후 검토;STANDARD=표준;NORMAL=일반;EMERGENCY=긴급;LOW=낮음;MEDIUM=중간;HIGH=높음;CRITICAL=심각;SUCCESSFUL=성공;PARTIAL=일부 성공;PROBLEM=문제;CHANGE=변경;RELEASE=릴리스;DEPENDS_ON=의존;
RUNS_ON=실행 위치;USES=사용;HOSTED_BY=호스팅;CONNECTS_TO=연결;AMBIGUOUS=식별 모호;DUPLICATE=중복;ACCEPTED=반영;POSTED=장부 반영;DEVICE=장비 단위;USER=사용자 단위;DAILY=매일;WEEKLY=매주;MANUAL=수동;SCHEDULE=예약;OK=정상;
LEAVE=휴직;TERMINATED=퇴직;SYSTEM=시스템 기본;CUSTOM=사용자 정의;NATIVE=고정 테이블 열;ENTITY=엔티티 데이터;ALN=문자 값 목록;NUMERIC=숫자 값·범위;SYNONYM=상태 동의어;TABLE=데이터 참조;EXTENSION=확장 속성;APPLIED=적용;
NOTHING=변경 없음;SUBMITTED=승인 요청;WORK_ORDER=작업 지시;KNOWLEDGE=지식;PERSON=담당자;TAKE=직접 접수;DONE=완료;DISCARDED=폐기;FAQ=자주 묻는 질문;KEDB=알려진 오류;GUIDE=작업 안내;PUBLISHED=게시;AUTO=자동;MONTHLY=월;QUARTERLY=분기;
YEARLY=연;HIGHER=높을수록 좋음;LOWER=낮을수록 좋음;IMPROVEMENT=개선;DEFECT=결함;EVENT=이벤트;MAJOR=중대;MINOR=경미;INFO=정보;CREATED=등록;COMMENTED=댓글 추가;CLEARED=경보 해제;IGNORED=무시;TEXT=문자;NUMBER=숫자;DATE=날짜;
BOOLEAN=예·아니요;DECIDED=결재 완료;JENKINS=Jenkins;GITHUB=GitHub Actions;TRIGGERED=실행 요청;FAILURE=실패;ERROR=호출 오류;ARCHIVED=보관;CI=구성항목;PRIORITY=우선순위;ASSIGNMENT=자동 할당;API_CLIENT=API 클라이언트;INTAKE=메일·이벤트 접수;
DISCOVERY=CI 자동 수집;PIPELINE=배포 파이프라인;GROUPWARE=그룹웨어;CHATOPS=메신저;VULN_FEED=취약점 점검;SIMILAR=유사 건;ASSIGNEE=담당자;ADOPTED=채택;DISMISSED=제외;NORMALIZED=표준 형식;TRIVY=Trivy;START=시작;CONDITION=조건 분기;
PARALLEL=병렬 분기;JOIN=합류;ACTION=액션;END=종료;STAGE=업무 단계;
IntakeChannel.min_severity:WARNING=경고;KnowledgeArticle.status:RETIRED=사용 중지;SlaContract.status:ACTIVE=시행 중;HRLink.status:ACTIVE=재직;Document.status:ACTIVE=사용 중;RoleDataPolicy.read_scope:NONE=허용 안 함;
RoleDataPolicy.write_scope:NONE=허용 안 함;RoleDataPolicy.read_scope:ASSIGNED=본인·할당 건;RoleDataPolicy.write_scope:ASSIGNED=본인·할당 건;ProcessRun.status:ACTIVE=진행 중;IntegrationCredential.auth_type:NONE=인증 없음;
PurchaseRequisition.status:PENDING=승인 대기;RequestApproval.status:PENDING=승인 대기;ChangeApproval.decision:PENDING=승인 대기;Feedback.status:ACCEPTED=접수;StockCount.status:OPEN=실사 중;AssetHistory.kind:RETURN=반납;
StockMovement.kind:RETURN=반납 입고;KnowledgeArticle.audience:PUBLIC=전체;KnowledgeArticle.audience:INTERNAL=담당자용;KnowledgeArticle.audience:GROUP=지정 그룹;StockMovement.kind:ISSUE=출고;WorkAssignment.kind:GROUP=그룹 배정;WorkAssignment.kind:PERSON=담당자 지정;ActionDefinition.kind:GROUP=액션 묶음;DiscoverySource.kind:SOURCE=출처;
Delegation.process:=모든 업무;Delegation.process:SERVICE_REQUEST=서비스 요청;Delegation.process:INCIDENT=장애;Delegation.process:PROBLEM=문제;Delegation.process:CHANGE=변경;Delegation.process:WORK_ORDER=작업지시;
Delegation.process:RELEASE=릴리스;Delegation.process:KNOWLEDGE=지식;Delegation.process:SLM=서비스수준;Delegation.process:PURCHASE=구매;Delegation.process:STD_EXCEPTION=표준 예외;Delegation.process:WORKFLOW=그 밖의 워크플로우;
ApprovalSeat.state:WAITING=차례 전;ApprovalSeat.state:ASKED=대기;ApprovalSeat.state:TOLD=참조;ApprovalSeat.state:DROPPED=결정 불필요;
TimelinessPolicy.basis:RECEIPT=접수 시각;RoleGrant.role:INTAKE=접수 담당;BOTH=그룹과 담당자;LaunchCheck.action:REOPENED=확정 풀기;EnvironmentChoice.value:=서버 설정을 따름;EnvironmentChoice.value:development=개발 환경;EnvironmentChoice.value:staging=검증 환경;EnvironmentChoice.value:production=운영 환경
'''


def _pairs(text): return dict(part.strip().split('=', 1) for part in text.replace('\n', '').split(';') if part.strip())


TABLE_NAMES = {name: (area, label) for area, items in AREAS for name, label in _pairs(items).items()}
FIELD_NAMES = _pairs(FIELDS)
CODE_NAMES = _pairs(CODES)


def table(app, model): return TABLE_NAMES[model if app == 'desk' else f'{app}.{model}']
def field(model, name): return FIELD_NAMES.get(f'{model}.{name}') or FIELD_NAMES[name]
def code(owner, value): return CODE_NAMES.get(f'{owner}:{value}') or CODE_NAMES[value]
