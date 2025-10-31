from sqlalchemy import Column, Integer, String, Boolean, Enum, DateTime, Text, ForeignKey
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship
from core.database import Base

class Node(Base):
    __tablename__ = "nodes"
    
    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    node_name = Column(String(100), nullable=False, index=True)
    host = Column(String(255), nullable=False)
    port = Column(Integer, default=22, nullable=False)
    login_type = Column(Enum("password", "key"), default="password", nullable=False)
    username = Column(String(100), nullable=False)
    password = Column(String(255), nullable=True)
    private_key = Column(Text, nullable=True)
    status = Column(Enum("online", "offline", "testing"), default="offline", nullable=False)
    os_type = Column(String(50), nullable=True)
    cpu_info = Column(String(255), nullable=True)
    memory_info = Column(String(255), nullable=True)
    disk_info = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    is_public = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # 关系
    creator = relationship("User", backref="nodes")
    partitions = relationship("NodePartition", back_populates="node", cascade="all, delete-orphan")
    task_nodes = relationship("TaskNode", back_populates="node")
    
    def __repr__(self):
        return f"<Node(id={self.id}, name={self.node_name}, host={self.host}, status={self.status})>"
    
    def to_dict(self):
        return {
            "id": self.id,
            "node_name": self.node_name,
            "host": self.host,
            "port": self.port,
            "login_type": self.login_type,
            "username": self.username,
            "status": self.status,
            "os_type": self.os_type,
            "cpu_info": self.cpu_info,
            "memory_info": self.memory_info,
            "disk_info": self.disk_info,
            "created_by": self.created_by,
            "is_public": self.is_public,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "partitions": [p.to_dict() for p in self.partitions] if self.partitions else []
        }

class NodePartition(Base):
    __tablename__ = "node_partitions"
    
    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    node_id = Column(Integer, ForeignKey("nodes.id"), nullable=False)
    partition_name = Column(String(100), nullable=False)
    mount_point = Column(String(255), nullable=False)
    filesystem = Column(String(50), nullable=True)
    total_size = Column(Integer, nullable=True)  # 单位：MB
    available_size = Column(Integer, nullable=True)  # 单位：MB
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # 关系
    node = relationship("Node", back_populates="partitions")
    task_nodes = relationship("TaskNode", back_populates="partition")
    
    def __repr__(self):
        return f"<NodePartition(id={self.id}, node_id={self.node_id}, name={self.partition_name})>"
    
    def to_dict(self):
        return {
            "id": self.id,
            "node_id": self.node_id,
            "partition_name": self.partition_name,
            "mount_point": self.mount_point,
            "filesystem": self.filesystem,
            "total_size": self.total_size,
            "available_size": self.available_size,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "used_percentage": self.calculate_used_percentage()
        }
    
    def calculate_used_percentage(self):
        """计算已使用百分比"""
        if self.total_size and self.available_size is not None:
            used = self.total_size - self.available_size
            return round((used / self.total_size) * 100, 2)
        return 0