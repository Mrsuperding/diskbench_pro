from sqlalchemy import Column, Integer, String, Boolean, Enum, DateTime, Text, DECIMAL, ForeignKey
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship
from core.database import Base

class TestCase(Base):
    __tablename__ = "test_cases"
    
    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    case_name = Column(String(200), nullable=False, index=True)
    description = Column(Text, nullable=True)
    io_engine = Column(String(50), default="libaio", nullable=False)
    block_size = Column(String(20), default="4k", nullable=False)
    queue_depth = Column(Integer, default=32, nullable=False)
    io_size = Column(String(20), default="1G", nullable=False)
    runtime = Column(Integer, default=60, nullable=False)
    rw_mode = Column(Enum("read", "write", "randread", "randwrite", "rw", "randrw"), 
                     default="read", nullable=False)
    rw_ratio = Column(String(10), default="50/50", nullable=False)
    compression_ratio = Column(DECIMAL(3, 2), default=0.00, nullable=False)
    direct_io = Column(Boolean, default=True, nullable=False)
    numjobs = Column(Integer, default=1, nullable=False)
    time_based = Column(Boolean, default=True, nullable=False)
    verify = Column(String(20), nullable=True)
    verify_fatal = Column(Boolean, default=False, nullable=False)
    group_reporting = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    is_public = Column(Boolean, default=False, nullable=False)
    is_template = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # 关系
    creator = relationship("User", backref="test_cases")
    tasks = relationship("Task", back_populates="test_case")
    
    def __repr__(self):
        return f"<TestCase(id={self.id}, name={self.case_name}, rw_mode={self.rw_mode})>"
    
    def to_dict(self):
        return {
            "id": self.id,
            "case_name": self.case_name,
            "description": self.description,
            "io_engine": self.io_engine,
            "block_size": self.block_size,
            "queue_depth": self.queue_depth,
            "io_size": self.io_size,
            "runtime": self.runtime,
            "rw_mode": self.rw_mode,
            "rw_ratio": str(self.rw_ratio),
            "compression_ratio": float(self.compression_ratio),
            "direct_io": self.direct_io,
            "numjobs": self.numjobs,
            "time_based": self.time_based,
            "verify": self.verify,
            "verify_fatal": self.verify_fatal,
            "group_reporting": self.group_reporting,
            "created_by": self.created_by,
            "is_public": self.is_public,
            "is_template": self.is_template,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }
    
    def generate_fio_command(self, filename: str = "testfile") -> str:
        """生成FIO命令"""
        cmd_parts = ["fio"]
        
        # 基本参数
        cmd_parts.append(f"--name={self.case_name}")
        cmd_parts.append(f"--filename={filename}")
        cmd_parts.append(f"--ioengine={self.io_engine}")
        cmd_parts.append(f"--bs={self.block_size}")
        cmd_parts.append(f"--iodepth={self.queue_depth}")
        cmd_parts.append(f"--size={self.io_size}")
        cmd_parts.append(f"--runtime={self.runtime}")
        cmd_parts.append(f"--rw={self.rw_mode}")
        
        # 读写比例
        if self.rw_mode in ["rw", "randrw"]:
            cmd_parts.append(f"--rwmixread={self.rw_ratio.split('/')[0]}")
        
        # 压缩比
        if self.compression_ratio > 0:
            cmd_parts.append(f"--buffer_compress_percentage={int(self.compression_ratio * 100)}")
        
        # 直接IO
        if self.direct_io:
            cmd_parts.append("--direct=1")
        
        # 作业数
        cmd_parts.append(f"--numjobs={self.numjobs}")
        
        # 基于时间的测试
        if self.time_based:
            cmd_parts.append("--time_based")
        
        # 验证
        if self.verify:
            cmd_parts.append(f"--verify={self.verify}")
            if self.verify_fatal:
                cmd_parts.append("--verify_fatal=1")
        
        # 组报告
        if self.group_reporting:
            cmd_parts.append("--group_reporting")
        
        # 输出格式
        cmd_parts.append("--output-format=json")
        
        return " ".join(cmd_parts)