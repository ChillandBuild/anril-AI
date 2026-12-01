import timer


def test_plan():
    assert timer.plan(300) == (280, 300)
    assert timer.plan(60) == (40, 60)
    assert timer.plan(15) == (7.5, 15)


async def test_run_calls_wrap_up_then_hang_up_in_order():
    log = []

    async def sleep(s): log.append(("sleep", s))
    async def wrap(): log.append("wrap")
    async def hang(): log.append("hang")

    await timer.run(300, wrap, hang, sleep=sleep)
    assert log == [("sleep", 280), "wrap", ("sleep", 20), "hang"]
