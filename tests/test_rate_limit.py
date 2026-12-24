"""Tests of ``core.resilience.rate_limit`` (TC-31, regression R-04)."""

import pytest

from core.resilience.rate_limit import (
    DEFAULT_REPLICAS,
    REPLICAS_ENV,
    WINDOW_SECONDS,
    FetcherQuota,
    RateLimitedError,
    RateLimiterRegistry,
    SlidingWindow,
    parse_replicas,
    pod_share,
    with_rate_limit,
)
from tests.support import FAMILY_A, FAMILY_B, FakeMonotonic

PROVIDER_QUOTA = 120
PODS = 4
POD_QUOTA = 30
BILL_QUOTA = 8
SEARCH_CALLS = 10
SMALL_QUOTA = 3
SIMULATION_QUOTA = 5
SIMULATION_STEP_SECONDS = 7.0
SIMULATION_STEPS = 200
JUST_BEFORE_EXPIRY = WINDOW_SECONDS - 0.1
IDLE_SECONDS = 600.0


def _admitted_in_a_row(window: SlidingWindow, max_calls: int, attempts: int) -> int:
    """Tries ``attempts`` calls at the same instant and returns how many were admitted."""

    return sum(window.try_acquire(max_calls) for _ in range(attempts))


class TestParseReplicas:
    """Reading of the number of pods."""

    def test_without_variable_a_single_pod_keeps_the_whole_quota(self) -> None:
        """Quando ninguém informa o número de pods, o serviço assume um só e usa a cota inteira."""

        # Arrange
        environ: dict[str, str] = {}

        # Act
        replicas = parse_replicas(environ)

        # Assert
        assert replicas == DEFAULT_REPLICAS

    def test_blank_variable_is_the_same_as_missing(self) -> None:
        """Quando o número de pods vem em branco, vale o padrão de um pod."""

        # Arrange
        environ = {REPLICAS_ENV: "   "}

        # Act
        replicas = parse_replicas(environ)

        # Assert
        assert replicas == DEFAULT_REPLICAS

    def test_informed_number_of_pods_is_used(self) -> None:
        """Quando o número de pods é informado com espaços, o serviço usa esse número."""

        # Arrange
        environ = {REPLICAS_ENV: f" {PODS} "}

        # Act
        replicas = parse_replicas(environ)

        # Assert
        assert replicas == PODS

    def test_environment_of_the_process_is_read_by_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Quando nenhum ambiente é passado, o serviço lê o número de pods do ambiente real."""

        # Arrange
        monkeypatch.setenv(REPLICAS_ENV, str(PODS))

        # Act
        replicas = parse_replicas()

        # Assert
        assert replicas == PODS

    @pytest.mark.parametrize("value", ["muitos", "1.5", "0", "-2"])
    def test_invalid_number_of_pods_stops_the_startup(self, value: str) -> None:
        """Quando o número de pods não é um inteiro maior que zero, a subida do serviço é barrada."""

        # Arrange
        environ = {REPLICAS_ENV: value}

        # Act / Assert
        with pytest.raises(ValueError, match=REPLICAS_ENV):
            parse_replicas(environ)


class TestSlidingWindow:
    """Window of 60 seconds that never exceeds the quota."""

    def test_calls_are_admitted_until_the_quota_is_reached(self, monotonic: FakeMonotonic) -> None:
        """O parceiro aceita chamadas até a cota e a chamada seguinte é recusada."""

        # Arrange
        window = SlidingWindow(monotonic)

        # Act
        admitted = _admitted_in_a_row(window, SMALL_QUOTA, SMALL_QUOTA + 2)

        # Assert
        assert admitted == SMALL_QUOTA

    def test_refused_call_does_not_take_a_slot(self, monotonic: FakeMonotonic) -> None:
        """Uma chamada recusada não ocupa vaga, então a vaga volta no momento certo."""

        # Arrange
        window = SlidingWindow(monotonic)
        window.try_acquire(1)
        monotonic.advance(WINDOW_SECONDS / 2)
        window.try_acquire(1)  # Refused: must not be counted.

        # Act
        monotonic.advance(WINDOW_SECONDS / 2)
        admitted = window.try_acquire(1)

        # Assert
        assert admitted is True

    def test_slot_returns_exactly_sixty_seconds_after_the_call(
        self, monotonic: FakeMonotonic
    ) -> None:
        """A vaga de uma chamada só volta 60 segundos depois dela, nem um instante antes."""

        # Arrange
        window = SlidingWindow(monotonic)
        window.try_acquire(1)
        monotonic.advance(JUST_BEFORE_EXPIRY)
        refused_before = window.try_acquire(1)

        # Act
        monotonic.advance(WINDOW_SECONDS - JUST_BEFORE_EXPIRY)
        admitted_at_sixty = window.try_acquire(1)

        # Assert
        assert (refused_before, admitted_at_sixty) == (False, True)

    def test_idle_period_does_not_accumulate_a_burst(self, monotonic: FakeMonotonic) -> None:
        """Depois de ficar parado por muito tempo, o serviço continua limitado à cota e não gasta o dobro."""

        # Arrange
        window = SlidingWindow(monotonic)
        _admitted_in_a_row(window, SMALL_QUOTA, SMALL_QUOTA)
        monotonic.advance(IDLE_SECONDS)

        # Act
        admitted = _admitted_in_a_row(window, SMALL_QUOTA, SMALL_QUOTA * 2)

        # Assert
        assert admitted == SMALL_QUOTA

    def test_no_interval_of_sixty_seconds_holds_more_than_the_quota(
        self, monotonic: FakeMonotonic
    ) -> None:
        """Em qualquer intervalo de 60 segundos o serviço nunca chama o parceiro mais vezes que a cota."""

        # Arrange
        window = SlidingWindow(monotonic)
        admitted_at: list[float] = []

        # Act
        for _ in range(SIMULATION_STEPS):
            if window.try_acquire(SIMULATION_QUOTA):
                admitted_at.append(monotonic())
            monotonic.advance(SIMULATION_STEP_SECONDS)

        # Assert
        busiest_interval = max(
            sum(1 for other in admitted_at if start <= other < start + WINDOW_SECONDS)
            for start in admitted_at
        )
        assert busiest_interval <= SIMULATION_QUOTA
        assert len(admitted_at) > SIMULATION_QUOTA

    def test_a_lower_limit_does_not_release_the_calls_already_counted(
        self, monotonic: FakeMonotonic
    ) -> None:
        """Quando o limite muda de uma categoria para outra, as chamadas já feitas continuam contando."""

        # Arrange
        window = SlidingWindow(monotonic)
        _admitted_in_a_row(window, PROVIDER_QUOTA, SEARCH_CALLS)

        # Act
        bill_admitted = window.try_acquire(BILL_QUOTA)
        search_admitted = window.try_acquire(PROVIDER_QUOTA)

        # Assert
        assert (bill_admitted, search_admitted) == (False, True)

    @pytest.mark.parametrize("max_calls", [0, -1])
    def test_limit_below_one_is_rejected(self, monotonic: FakeMonotonic, max_calls: int) -> None:
        """Um limite menor que uma chamada por minuto é recusado como configuração inválida."""

        # Arrange
        window = SlidingWindow(monotonic)

        # Act / Assert
        with pytest.raises(ValueError, match="at least 1"):
            window.try_acquire(max_calls)

    def test_real_monotonic_clock_is_used_by_default(self) -> None:
        """Sem relógio informado, a janela usa o relógio real e admite a primeira chamada."""

        # Arrange
        window = SlidingWindow()

        # Act
        admitted = window.try_acquire(1)

        # Assert
        assert admitted is True


class TestPodShare:
    """Division of the provider quota among the pods."""

    def test_quota_is_split_evenly_among_the_pods(self) -> None:
        """Com 120 chamadas por minuto e 4 pods, cada pod fica com 30."""

        # Arrange / Act
        share = pod_share(PROVIDER_QUOTA, PODS)

        # Assert
        assert share == POD_QUOTA

    def test_share_is_rounded_down(self) -> None:
        """Quando a divisão não é exata, a parte do pod é arredondada para baixo."""

        # Arrange
        quota = 10
        pods = 3

        # Act
        share = pod_share(quota, pods)

        # Assert
        assert share == 3

    def test_share_is_never_below_one_call(self) -> None:
        """Quando há mais pods que chamadas por minuto, cada pod ainda pode fazer uma chamada."""

        # Arrange
        quota = 1
        pods = 4

        # Act
        share = pod_share(quota, pods)

        # Assert
        assert share == 1

    @pytest.mark.parametrize(("quota", "pods"), [(0, 1), (1, 0), (-5, 2)])
    def test_invalid_quota_or_pods_is_rejected(self, quota: int, pods: int) -> None:
        """Cota ou número de pods menores que um são recusados."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError, match="at least 1"):
            pod_share(quota, pods)


class TestRateLimiterRegistry:
    """One window per fetcher, shared by every category."""

    def test_quota_of_the_pod_is_the_share_of_the_limit(self, monotonic: FakeMonotonic) -> None:
        """O pod recebe só a sua parte do limite que o orquestrador devolveu."""

        # Arrange
        registry = RateLimiterRegistry(PODS, monotonic)

        # Act
        quota = registry.bucket_for(FAMILY_A, PROVIDER_QUOTA)

        # Assert
        assert quota.max_calls == POD_QUOTA

    def test_search_and_bill_spend_the_same_quota_of_the_provider(
        self, monotonic: FakeMonotonic
    ) -> None:
        """A consulta e o boleto gastam a mesma cota do parceiro, e trocar o limite não zera a contagem."""

        # Arrange
        registry = RateLimiterRegistry(monotonic=monotonic)
        search_quota = registry.bucket_for(FAMILY_A, PROVIDER_QUOTA)
        for _ in range(SEARCH_CALLS):
            search_quota.try_acquire()

        # Act
        bill_admitted = registry.bucket_for(FAMILY_A, BILL_QUOTA).try_acquire()
        search_admitted = registry.bucket_for(FAMILY_A, PROVIDER_QUOTA).try_acquire()

        # Assert
        assert (bill_admitted, search_admitted) == (False, True)

    def test_each_fetcher_has_its_own_window(self, monotonic: FakeMonotonic) -> None:
        """Esgotar a cota de um parceiro não impede as chamadas ao outro."""

        # Arrange
        registry = RateLimiterRegistry(monotonic=monotonic)
        registry.bucket_for(FAMILY_A, 1).try_acquire()

        # Act
        other_admitted = registry.bucket_for(FAMILY_B, 1).try_acquire()
        same_admitted = registry.bucket_for(FAMILY_A, 1).try_acquire()

        # Assert
        assert (other_admitted, same_admitted) == (True, False)

    def test_pod_never_goes_over_its_share_in_sixty_seconds(self, monotonic: FakeMonotonic) -> None:
        """Num pico, o pod aceita só a sua parte, recusa a seguinte e volta a aceitar 60 segundos depois."""

        # Arrange
        registry = RateLimiterRegistry(PODS, monotonic)
        quota = registry.bucket_for(FAMILY_A, PROVIDER_QUOTA)
        burst = [quota.try_acquire() for _ in range(POD_QUOTA + 1)]
        monotonic.advance(WINDOW_SECONDS)

        # Act
        after_sixty_seconds = quota.try_acquire()

        # Assert
        assert burst == [True] * POD_QUOTA + [False]
        assert after_sixty_seconds is True

    def test_registry_needs_at_least_one_pod(self) -> None:
        """Não existe serviço com zero pods: a configuração é recusada."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError, match="replicas"):
            RateLimiterRegistry(0)

    def test_limit_below_one_is_rejected(self) -> None:
        """O orquestrador devolvendo limite zero é tratado como configuração inválida."""

        # Arrange
        registry = RateLimiterRegistry()

        # Act / Assert
        with pytest.raises(ValueError, match="at least 1"):
            registry.bucket_for(FAMILY_A, 0)


class TestWithRateLimit:
    """Decorator that takes a slot before each call."""

    async def test_call_goes_through_while_there_is_room(self, monotonic: FakeMonotonic) -> None:
        """Enquanto há vaga na janela, a chamada ao parceiro é feita e o resultado volta."""

        # Arrange
        quota = RateLimiterRegistry(monotonic=monotonic).bucket_for(FAMILY_A, 1)

        @with_rate_limit(quota)
        async def call(value: int) -> int:
            return value * 2

        # Act
        result = await call(21)

        # Assert
        assert result == 42

    async def test_call_is_skipped_when_the_window_is_full(self, monotonic: FakeMonotonic) -> None:
        """Quando a janela está cheia, o parceiro nem é chamado e o serviço avisa que o limite acabou."""

        # Arrange
        quota = FetcherQuota(SlidingWindow(monotonic), 1)
        calls: list[int] = []

        @with_rate_limit(quota)
        async def call() -> None:
            calls.append(1)

        await call()

        # Act
        with pytest.raises(RateLimitedError):
            await call()

        # Assert
        assert calls == [1]

    def test_rate_limited_error_is_not_retryable(self) -> None:
        """Esgotar a cota não é uma falha passageira: tentar de novo logo em seguida não adianta."""

        # Arrange / Act
        retryable = getattr(RateLimitedError("x"), "retryable", False)

        # Assert
        assert retryable is False
