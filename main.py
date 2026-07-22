"""最简单的测试后端项目。

供 event-analysis-agent 测试用：3 张数据库表 + 模拟业务逻辑 + 生成日志。
"""

from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker

# ==================== 数据库 ====================
DATABASE_URL = "mysql+asyncmy://root:xiaofeng123@localhost:3306/business_db"

engine = create_engine(
    DATABASE_URL.replace("+asyncmy", "+pymysql").replace("asyncmy://", "pymysql://"),
    echo=False,
)
SessionLocal = sessionmaker(bind=engine)

Path("logs").mkdir(exist_ok=True)
logger.add("logs/app.log", rotation="1 MB", level="INFO")


class Base(DeclarativeBase):
    pass


# ---- 3 张表 ----
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    name = Column(String(50))
    email = Column(String(100))
    status = Column(String(20), default="active")  # active / frozen / disabled
    orders = relationship("Order", back_populates="user")


class Product(Base):
    __tablename__ = "products"
    id = Column(Integer, primary_key=True)
    name = Column(String(100))
    price = Column(Float)
    stock = Column(Integer, default=0)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    product_id = Column(Integer, ForeignKey("products.id"))
    status = Column(String(20), default="pending")  # pending/paid/refunding/failed
    amount = Column(Float)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    user = relationship("User", back_populates="orders")
    product = relationship("Product")


# ==================== API ====================
app = FastAPI(title="测试后端")


class RefundRequest(BaseModel):
    order_id: int


def _get_db() -> Session:
    return SessionLocal()


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)
    db = _get_db()
    # 插入测试数据（幂等）
    if not db.query(User).first():
        db.add_all([
            User(id=1, name="张三", email="zhangsan@test.com", status="active"),
            User(id=2, name="李四", email="lisi@test.com", status="frozen"),
            Product(id=1, name="会员卡", price=99.0, stock=500),
            Product(id=2, name="交通卡充值", price=50.0, stock=0),
            Order(id=100, user_id=1, product_id=1, status="paid", amount=99.0),
            Order(id=101, user_id=2, product_id=1, status="paid", amount=99.0),
        ])
        db.commit()
    db.close()
    logger.info("测试数据库初始化完成")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/refund")
def refund(req: RefundRequest):
    """退卡接口 — 故意埋了一些 bug 用于测试 Agent 分析"""
    db = _get_db()
    order = db.query(Order).filter(Order.id == req.order_id).first()

    if not order:
        logger.error(f"退款失败: 订单 {req.order_id} 不存在")
        raise HTTPException(404, "订单不存在")

    if order.status != "paid":
        logger.error(f"退款失败: 订单 {req.order_id} 状态={order.status}，不可退款")
        raise HTTPException(400, "订单状态不可退款")

    user = order.user
    if user.status == "frozen":
        logger.error(
            f"退款失败: 用户 {user.name}(id={user.id}) 账户被冻结，订单 {req.order_id}"
        )
        raise HTTPException(400, "用户账户异常")

    product = order.product
    if product.stock < 0:
        logger.critical(
            f"数据异常: 产品 {product.name} 库存为负数 ({product.stock})，订单 {req.order_id}"
        )
        raise HTTPException(500, "系统数据异常")

    # 模拟偶尔的 HSM 超时
    import random
    if random.random() < 0.3:
        logger.error(
            "HSM key operation timeout after 30000ms | "
            f"order={req.order_id} service=payment-api"
        )
        raise HTTPException(503, "支付服务暂不可用")

    order.status = "refunding"
    db.commit()
    logger.info(f"退款处理中: 订单 {req.order_id} 金额 {order.amount}")

    return {"status": "processing", "order_id": req.order_id}


@app.get("/users/{user_id}")
def get_user(user_id: int):
    db = _get_db()
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        logger.warning(f"查询不存在用户: {user_id}")
        raise HTTPException(404, "用户不存在")
    return {"id": user.id, "name": user.name, "email": user.email, "status": user.status}


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    db = _get_db()
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        logger.warning(f"查询不存在订单: {order_id}")
        raise HTTPException(404, "订单不存在")
    return {
        "id": order.id, "user": order.user.name,
        "product": order.product.name, "status": order.status,
        "amount": order.amount,
    }


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8001, reload=True)
